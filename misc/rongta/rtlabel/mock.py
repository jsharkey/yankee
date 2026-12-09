"""A fake TH110/TM95 speaking the RT protocol over TCP.

It answers the handshake, checks the auth digest, decodes Huffman image jobs back
into PNGs and tracks a fake print status. Useful for developing the UI without
hardware:  ``rtlabel mock --port 9100 --out prints/``  then connect the web
UI with transport "tcp" and address "127.0.0.1:9100".
"""

from __future__ import annotations

import argparse
import asyncio
import json
import struct
import logging
import time
from pathlib import Path
from typing import Optional

from . import protocol as P
from .huffman import decode_bag, rebuild_tree
from .protocol import Cmd, FrameParser

log = logging.getLogger("rtlabel.mock")


class MockPrinter:
    def __init__(self, sn: str = "TH110MOCK0001", head_dots: int = 96, max_frame: int = 2050,
                 out_dir: Optional[Path] = None, model: str = "TH110"):
        self.sn, self.head_dots, self.max_frame = sn, head_dots, max_frame
        self.model = model
        self.out_dir = out_dir
        self.prints: list[dict] = []
        self.received: list[P.Frame] = []
        self.authed: Optional[bool] = None
        self.density: Optional[bytes] = None
        self.cutting = 0               # TH110 default: OFF
        self.chain_margin = False      # simulate the device's Label margin = Chain
        self.cut_seconds = 0.0         # with cutting on: how long "you" take to cut and press Enter
        self.cut_until = 0.0           # busy (05 20 = 2) until then
        self.jams = 0                  # labels sent while the printer waited for a cut
        self._img: Optional[dict] = None

    @staticmethod
    def tlv(*records) -> bytes:
        """(tag, value) pairs; ints are encoded as u16le (u32le if large), str as ascii."""
        out = b""
        for tag, v in records:
            if isinstance(v, int):
                v = v.to_bytes(4 if v > 0xFFFF or tag == 1 and v >= 0x80 else 2, "little")
            elif isinstance(v, str):
                v = v.encode()
            out += bytes([tag]) + struct.pack("<H", len(v)) + v
        return out

    def reply(self, cmd: int, obj=None, ok: bool = True, data: bytes = b"") -> bytes:
        if obj is not None:
            data = json.dumps(obj).encode()
        return P.build_frame(cmd, data, status=P.STATUS_OK if ok else P.STATUS_ERROR)

    def handle(self, f: P.Frame) -> bytes:
        self.received.append(f)
        c = f.cmd
        if c == Cmd.PROTOCOL_INFO:
            return self.reply(c, data=self.tlv((1, 26), (2, 0), (3, self.max_frame)))
        if c == Cmd.DEV_SN:
            return self.reply(c, data=self.sn.encode())
        if c == Cmd.DEV_INFO:
            return self.reply(c, {"DevName": f"{self.model}-MOCK", "SN": self.sn,
                                  "Firmware": "V0.00 mock", "HWVer": "MOCK"})
        if c == Cmd.DEV_PRODUCT_MODEL:
            return self.reply(c, data=self.tlv((1, 2), (2, 1), (3, 203), (4, self.head_dots)))
        if c == Cmd.AUTH_MD5:
            self.authed = f.data == P.auth_digest(self.sn)   # the real TH110 accepts any digest
            return self.reply(c, ok=self.authed)
        if c == Cmd.HANDSHAKE_NONCE:
            nonce = f.data[3:19].decode(errors="replace")
            return self.reply(c, data=self.tlv((1, nonce), (2, "0" * 32), (3, self.sn), (4, "0" * 16)))
        if c == Cmd.BATTERY:
            return self.reply(c, data=self.tlv((1, 6), (2, 1000), (3, b"\x00")))
        if c == Cmd.PRINT_STATUS:
            busy = self._img is not None
            return self.reply(c, data=self.tlv((1, (0x80 if busy else 0).to_bytes(4, "little")), (2, b"\x00")))
        if c == Cmd.CUTTING:   # TH110 answers one raw byte (00 = off)
            return self.reply(c, data=bytes([self.cutting]))
        if c == Cmd.SET_CUTTING:  # set reply not captured yet; assumed raw byte, 00 = refused
            if self.chain_margin and f.data[:1] == b"\x01":
                return self.reply(c, data=b"\x00")
            self.cutting = f.data[0] if f.data else self.cutting
            return self.reply(c, data=b"\x01")
        if c == Cmd.ENABLE_PRINT_STATE:
            busy = self._img is not None or time.time() < self.cut_until
            return self.reply(c, data=bytes([2 if busy else 1]))
        if c == Cmd.SET_HEAT_DENSITY:
            self.density = f.data
            return self.reply(c, ok=True)
        if c == Cmd.IMAGE_START:
            if time.time() < self.cut_until:
                self.jams += 1
                log.warning("label sent while waiting for the cut: a real printer jams here")
            self._img = {"tree": None, "rows": bytearray(), "row_bytes": None, "t": time.time()}
            return b""
        if c == Cmd.IMAGE_TREE and self._img is not None:
            self._img["tree"] = rebuild_tree(f.data)
            return b""
        if c == Cmd.IMAGE_DATA and self._img is not None:
            self._img["row_bytes"] = int.from_bytes(f.data[5:7], "little")
            self._img["rows"] += decode_bag(self._img["tree"], f.data[11:])
            return b""
        if c == Cmd.IMAGE_END and self._img is not None:
            self._finish()
            return self.reply(Cmd.PRINT_STATUS_PUSH, data=self.tlv((1, bytes(4)), (2, b"\x00")))
        if f.status == P.STATUS_REQUEST and c not in (Cmd.APP_CONNECTED,):
            return self.reply(c, ok=True)        # generic empty acknowledgement
        return b""

    def _finish(self) -> None:
        img, self._img = self._img, None
        if self.cutting:
            self.cut_until = time.time() + self.cut_seconds
        rb = img["row_bytes"] or (self.head_dots // 8)
        raster = bytes(img["rows"])
        entry = {"width": rb * 8, "height": len(raster) // rb, "raster": raster}
        self.prints.append(entry)
        if self.out_dir:
            from PIL import Image
            self.out_dir.mkdir(parents=True, exist_ok=True)
            im = Image.frombytes("1", (rb * 8, len(raster) // rb), raster)
            from PIL import ImageOps
            im = ImageOps.invert(im.convert("L"))
            path = self.out_dir / f"print-{len(self.prints):03d}.png"
            im.save(path)
            log.info("printed %dx%d -> %s", entry["width"], entry["height"], path)

    async def serve(self, host: str = "127.0.0.1", port: int = 9100) -> asyncio.AbstractServer:
        async def client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            parser = FrameParser(max_len=0xFFFF)
            try:
                while data := await reader.read(65536):
                    out = b"".join(self.handle(fr) for fr in parser.feed(data))
                    if out:
                        writer.write(out)
                        await writer.drain()
            except ConnectionError:
                pass
            finally:
                writer.close()
        return await asyncio.start_server(client, host, port)


def main() -> None:
    ap = argparse.ArgumentParser(description="Mock Rongta tape label printer over TCP")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9100)
    ap.add_argument("--out", type=Path, default=Path("mock-prints"))
    ap.add_argument("--head-dots", type=int, default=96)
    ap.add_argument("--max-frame", type=int, default=2050)
    ap.add_argument("--model", default="TH110")
    ap.add_argument("--cut-seconds", type=float, default=5.0,
                    help="with cutting on, stay busy this long after each label (you cutting)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    async def run():
        m = MockPrinter(sn=f"{a.model}MOCK0001", head_dots=a.head_dots, max_frame=a.max_frame,
                        out_dir=a.out, model=a.model)
        m.cut_seconds = a.cut_seconds
        srv = await m.serve(a.host, a.port)
        log.info("mock printer listening on %s:%d, prints go to %s", a.host, a.port, a.out)
        async with srv:
            await srv.serve_forever()
    asyncio.run(run())


if __name__ == "__main__":
    main()
