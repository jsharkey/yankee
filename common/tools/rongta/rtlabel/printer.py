"""High level asyncio client for the TM95."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any, Callable, Optional

from . import models
from . import protocol as P
from .huffman import image_frames
from .protocol import Cmd, Frame, FrameParser
from .transport import Transport

log = logging.getLogger(__name__)

#: status bits that mean the next label can't print (cover open, out of tape, jam, overheating,
#: no cartridge, cutter error)
BLOCKING_STATUS = 0x1 | 0x2 | 0x4 | 0x8 | 0x10 | 0x100

DEFAULT_MAX_FRAME = 512      # used until the printer reports pBuffLength
DEFAULT_HEAD_DOTS = 96       # 12 mm at 8 dots/mm; replaced by widthMaxDot


class PrinterError(Exception):
    pass


class Printer:
    def __init__(self, transport: Transport, odm: int = P.ODM_TAPE, log_size: int = 400,
                 model: Optional[str] = None, max_frame: Optional[int] = None):
        self.transport = transport
        self.max_frame_override = max_frame
        self.model = models.get(model) if model else models.DEFAULT
        self._model_forced = bool(model)
        self.odm = odm
        self.parser = FrameParser()
        self.log: deque[dict] = deque(maxlen=log_size)
        self.info: dict[str, Any] = {}
        self.status_bits: int = 0
        self.connected = False
        self.authenticated: Optional[bool] = None
        self._waiters: dict[int, list[asyncio.Future]] = {}
        self._events: list[asyncio.Queue] = []
        transport.on_data = self._on_bytes
        transport.on_close = self._on_close

    # --- properties derived from the handshake -----------------------------------

    @property
    def max_frame(self) -> int:
        if self.max_frame_override:
            return self.max_frame_override
        try:
            v = int(self.info.get("protocol", {}).get("pBuffLength", 0))
        except (TypeError, ValueError):
            v = 0
        return v if v >= 64 else DEFAULT_MAX_FRAME

    @property
    def head_dots(self) -> int:
        try:
            v = int(self.info.get("model", {}).get("widthMaxDot", 0))
        except (TypeError, ValueError):
            v = 0
        return v if v > 0 else self.model.head_dots

    @property
    def dpi(self) -> int:
        try:
            return int(self.info.get("model", {}).get("dpi", 203)) or 203
        except (TypeError, ValueError):
            return 203

    def state(self) -> dict:
        return {
            "connected": self.connected,
            "model": self.model.to_dict(),
            "transport": self.transport.description,
            "authenticated": self.authenticated,
            "info": self.info,
            "max_frame": self.max_frame,
            "head_dots": self.head_dots,
            "dpi": self.dpi,
            "status_bits": self.status_bits,
            "status": P.decode_status_bits(self.status_bits),
        }

    # --- IO ----------------------------------------------------------------------

    def _record(self, direction: str, frame: Frame) -> None:
        entry = {"t": round(time.time(), 3), "dir": direction, **frame.describe()}
        self.log.append(entry)
        for q in list(self._events):
            q.put_nowait(entry)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._events.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        if q in self._events:
            self._events.remove(q)

    def _on_bytes(self, data: bytes) -> None:
        for frame in self.parser.feed(data):
            self._record("rx", frame)
            self._handle(frame)

    def _on_close(self, exc: Optional[BaseException]) -> None:
        if self.connected:
            log.warning("printer connection closed: %s", exc)
        self.connected = False
        for futs in self._waiters.values():
            for f in futs:
                if not f.done():
                    f.set_exception(PrinterError("connection closed"))
        self._waiters.clear()

    def _handle(self, f: Frame) -> None:
        j = f.fields() or {}
        cmd = f.cmd
        if cmd == Cmd.PROTOCOL_INFO:
            self.info["protocol"] = j
        elif cmd == Cmd.DEV_SN:
            self.info["sn"] = str(j.get("sn", ""))
        elif cmd == Cmd.DEV_INFO:
            self.info["device"] = j
            if not self.info.get("sn") and j.get("SN"):
                self.info["sn"] = str(j["SN"])
        elif cmd == Cmd.DEV_PRODUCT_MODEL:
            self.info["model"] = j
        elif cmd == Cmd.BATTERY:
            self.info["battery"] = j
        elif cmd == Cmd.AUTH_MD5:
            self.authenticated = f.ok
        elif cmd == Cmd.HANDSHAKE_NONCE:
            self.info["handshake"] = j
        elif cmd in (Cmd.PRINT_STATUS, Cmd.PRINT_STATUS_PUSH):
            try:
                self.status_bits = int(j.get("printStatus", 0)) & 0xFFFFFFFF
            except (TypeError, ValueError):
                pass
        for fut in self._waiters.pop(cmd, []):
            if not fut.done():
                fut.set_result(f)

    async def send(self, blob: bytes) -> None:
        for frame in FrameParser(max_len=0xFFFF).feed(blob):
            self._record("tx", frame)
        await self.transport.write(blob)

    def _expect(self, cmd: int) -> asyncio.Future:
        fut = asyncio.get_running_loop().create_future()
        self._waiters.setdefault(int(cmd), []).append(fut)
        return fut

    async def request(self, cmd: int, data: Optional[bytes] = None, timeout: float = 3.0,
                      blob: Optional[bytes] = None) -> Frame:
        fut = self._expect(cmd)
        if blob is None:
            blob = P.query(cmd, self.odm) if data is None else P.build_frame(cmd, data, odm=self.odm)
        await self.send(blob)
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise PrinterError(f"no reply to {Cmd(cmd).name if cmd in Cmd._value2member_map_ else hex(cmd)}")

    async def _wait_any(self, cmds: list[int], timeout: float) -> dict[int, Frame]:
        futs = {c: self._expect(c) for c in cmds}
        done, _ = await asyncio.wait(futs.values(), timeout=timeout)
        return {c: f.result() for c, f in futs.items() if f in done and not f.exception()}

    # --- connection --------------------------------------------------------------

    async def connect(self, timeout: float = 6.0) -> dict:
        """Open the transport and run the app's two-stage handshake."""
        await self.transport.open()
        self.connected = True
        try:
            stage1 = asyncio.ensure_future(self._wait_any([Cmd.PROTOCOL_INFO, Cmd.DEV_SN, Cmd.DEV_INFO], timeout))
            await self.send(P.protocol_request(self.odm))
            got = await stage1
            if Cmd.PROTOCOL_INFO not in got:
                log.warning("printer did not answer PROTOCOL_INFO; continuing with defaults")
            stage2 = asyncio.ensure_future(self._wait_any(
                [Cmd.DEV_PRODUCT_MODEL, Cmd.AUTH_MD5, Cmd.HANDSHAKE_NONCE, Cmd.BATTERY], timeout))
            await self.send(P.handshake_request(self.info.get("sn", ""), odm=self.odm))
            await stage2
            await self.send(P.app_connected(self.odm))
            if not self._model_forced:
                self.model = models.detect(self.info.get("device", {}).get("DevName"),
                                           self.info.get("model", {}).get("devProdType"),
                                           getattr(self.transport, "name_hint", None))
        except Exception:
            await self.disconnect()
            raise
        return self.state()

    async def disconnect(self) -> None:
        self.connected = False
        await self.transport.close()

    # --- commands ----------------------------------------------------------------

    async def refresh(self) -> dict:
        for cmd in (Cmd.BATTERY, Cmd.PRINT_STATUS):
            try:
                await self.request(cmd, timeout=2.0)
            except PrinterError as e:
                log.info("%s", e)
        return self.state()

    async def set_density(self, level: int, value: Optional[int] = None) -> None:
        await self.send(P.set_density(level, value, self.odm))

    async def set_speed(self, speed: int) -> None:
        await self.send(P.set_speed(speed, self.odm))

    async def feed(self, dots: int, direction: int = 1) -> None:
        await self.send(P.feed(dots, direction, self.odm))

    @staticmethod
    def _flag(frame: Frame, key: str) -> Optional[int]:
        """Read a 0/1 setting from a reply that may be JSON, TLV or a bare byte."""
        f = frame.fields() or {}
        v = f.get(key, f.get("tag1"))
        if v is None and frame.data:
            v = frame.data[0] if len(frame.data) == 1 else None
        try:
            return int(str(v).strip()) if v is not None else None
        except ValueError:
            return None

    async def get_cutting(self) -> Optional[bool]:
        """The app's "Enable Cutting" switch (05 24). None if the printer gives no usable answer."""
        v = self._flag(await self.request(Cmd.CUTTING, timeout=3.0), "getManualCuttingAlert")
        self.info["cutting"] = None if v is None else bool(v)
        return self.info["cutting"]

    async def set_cutting(self, enabled: bool) -> dict:
        """05 25. The app treats a reply of "0" as refused: the printer's own *Label margin*
        setting is "Chain", which does not allow cutting."""
        reply = await self.request(Cmd.SET_CUTTING, blob=P.set_cutting(enabled, self.odm), timeout=3.0)
        accepted = self._flag(reply, "setManualCuttingAlert") != 0 and reply.ok
        try:
            now = await self.get_cutting()
        except PrinterError:
            now = None
        return {"accepted": accepted, "cutting": now}

    async def read_settings(self) -> dict:
        """Query every print-engine setting the app knows how to read (diagnostics)."""
        out: dict[str, Any] = {}
        for cmd in (Cmd.CUTTING, Cmd.HEAT_DENSITY, Cmd.PRINT_SPEED, Cmd.PAPER_TYPE, Cmd.FEEDBACK_LENGTH,
                    Cmd.CANVAS_SHIFT, Cmd.PRINT_MODE, Cmd.ENGINE_TYPE, Cmd.TOTAL_MILEAGE, Cmd.PRINT_STATUS):
            try:
                f = await self.request(cmd, timeout=2.5)
                d = f.describe()
                out[cmd.name] = d.get("json", d.get("hex", "")) if f.ok or f.data else f"status {d['status']}"
            except PrinterError:
                out[cmd.name] = None
        cut = out.get("CUTTING")
        if isinstance(cut, dict) and "getManualCuttingAlert" in cut:
            self.info["cutting"] = bool(cut["getManualCuttingAlert"])
        return out

    async def raw(self, group: int, sub: int, data: bytes = b"", wait: float = 2.0) -> Optional[Frame]:
        cmd = (group << 8) | sub
        try:
            return await self.request(cmd, data if data else None, timeout=wait)
        except PrinterError:
            return None

    async def print_raster(self, raster: bytes, width: int, height: int, copies: int = 1,
                           density: Optional[tuple[int, Optional[int]]] = None,
                           feed_dots: int = 0, wait: bool = True, timeout: float = 60.0) -> dict:
        """Send a 1-bit raster (rows of width/8 bytes, MSB first, 1 = black)."""
        return await self.print_rasters([(raster, width, height)], copies, density, feed_dots, wait, timeout)

    async def print_rasters(self, rasters: list[tuple[bytes, int, int]], copies: int = 1,
                            density: Optional[tuple[int, Optional[int]]] = None,
                            feed_dots: int = 0, wait: bool = True, timeout: float = 60.0,
                            progress: Optional[Callable[[int, int, int], None]] = None,
                            stop: Optional[Callable[[], bool]] = None,
                            waiting: Optional[Callable[[bool], None]] = None) -> dict:
        """Print several labels in order, ``copies`` of each, one job per label (like the app).

        Between jobs it waits until the printer is no longer printing (up to ``timeout`` s),
        and before each job it asks the printer whether it is ready (``05 20``, as the app does),
        which with Cutting on stays "busy" until you have cut and pressed Enter. Sending the
        next label while the printer waits for the cut jams the tape. ``progress(n, total,
        index)`` is called before each job; ``waiting(True/False)`` around waits for the
        printer; ``stop()`` returning true ends the run after the current label."""
        if not self.connected:
            raise PrinterError("not connected")
        if self.status_bits & 0x3:
            log.warning("printer reports %s", P.decode_status_bits(self.status_bits))
        framed = [image_frames(r, w, h, self.max_frame, self.odm) for r, w, h in rasters]
        jobs = [b"".join(f) for f in framed]
        order = [i for i in range(len(jobs)) for _ in range(max(1, copies))]
        if density is not None:
            await self.set_density(*density)
            await asyncio.sleep(0.1)
        t0 = time.time()
        sent = 0
        total_bytes = 0
        for k, i in enumerate(order):
            if stop and stop():
                break
            if k and self.status_bits & BLOCKING_STATUS:
                raise PrinterError("printer stopped: " + ", ".join(P.decode_status_bits(self.status_bits)) +
                                   f" ({sent} of {len(order)} labels printed)")
            if wait:
                await self.wait_ready(timeout, waiting=waiting, stop=stop)
                if stop and stop():
                    break
            if progress:
                progress(k + 1, len(order), i)
            await self.send(jobs[i])
            sent += 1
            total_bytes += len(jobs[i])
            if feed_dots:
                await asyncio.sleep(0.1)
                await self.feed(feed_dots)
            if wait:
                await self._wait_idle(timeout)
            elif k + 1 < len(order):
                await asyncio.sleep(1.0)
        return {"frames": sum(len(framed[i]) for i in order[:sent]), "labels": sent, "total": len(order), "bytes": total_bytes, "copies": copies,
                "stopped": sent < len(order), "seconds": round(time.time() - t0, 2),
                "status": P.decode_status_bits(self.status_bits)}

    async def busy_state(self) -> Optional[int]:
        """``05 20``: 2 means busy (printing, or waiting for you to cut). None if unsupported."""
        try:
            return self._flag(await self.request(Cmd.ENABLE_PRINT_STATE, timeout=4.0), "printerBusyState")
        except PrinterError:
            return None

    ready_poll = 2.0   # seconds between 05 20 polls (the app's interval)

    async def wait_ready(self, timeout: float = 600.0, poll: Optional[float] = None,
                         waiting: Optional[Callable[[bool], None]] = None,
                         stop: Optional[Callable[[], bool]] = None) -> bool:
        """Wait until the printer says it can take the next label (the app polls every 2 s,
        up to 180 times). Returns False if it stayed busy or doesn't answer."""
        deadline = time.time() + timeout
        flagged = False
        try:
            while True:
                state = await self.busy_state()
                if state is None:
                    return False          # firmware without 05 20: rely on PRINT_STATUS
                if state != 2:
                    return True
                if not flagged and waiting:
                    waiting(True)
                    flagged = True
                if time.time() >= deadline or (stop and stop()) or not self.connected:
                    return False
                await asyncio.sleep(self.ready_poll if poll is None else poll)
        finally:
            if flagged and waiting:
                waiting(False)

    async def _wait_idle(self, timeout: float) -> None:
        """Poll PRINT_STATUS until the 'printing' bit (0x80) clears.

        On the TH110 the reply is delayed while the head is busy (2.4 s observed), and the
        printer also pushes PRINT_STATUS_PUSH by itself, which updates status_bits too."""
        deadline = time.time() + timeout
        await asyncio.sleep(0.5)
        misses = 0
        while time.time() < deadline:
            try:
                await self.request(Cmd.PRINT_STATUS, timeout=5.0)
                misses = 0
            except PrinterError:
                misses += 1
                if misses >= 3 or not self.connected:
                    return
            if not self.status_bits & 0x80:
                return
            await asyncio.sleep(0.5)
