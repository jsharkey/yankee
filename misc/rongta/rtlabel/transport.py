"""Byte transports to the printer.

The official app talks to the TM95 over Bluetooth Classic SPP (RFCOMM). The SDK
also has a BLE path (service ff00: write ff02, notify ff01, flow-control ff03).

* ``RfcommTransport`` - Linux, Python's built-in AF_BLUETOOTH sockets (no deps).
* ``SerialTransport`` - any OS where the paired printer shows up as a serial port
  (/dev/rfcomm0, /dev/cu.TM95-xxxx on macOS, COMx on Windows). Needs ``pyserial``.
* ``BleTransport``    - BLE via ``bleak`` (experimental).
* ``TcpTransport``    - raw TCP; used by the bundled mock printer and for testing.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import socket
import threading
from typing import Callable, Optional

log = logging.getLogger(__name__)

DataCallback = Callable[[bytes], None]

BLE_SERVICE = "0000ff00-0000-1000-8000-00805f9b34fb"
BLE_NOTIFY = "0000ff01-0000-1000-8000-00805f9b34fb"
BLE_WRITE = "0000ff02-0000-1000-8000-00805f9b34fb"
BLE_FLOW = "0000ff03-0000-1000-8000-00805f9b34fb"
SPP_UUID = "00001101-0000-1000-8000-00805f9b34fb"


class TransportError(Exception):
    pass


class Transport:
    """Base class. Subclasses call ``self._deliver(data)`` from any thread."""

    kind = "base"

    def __init__(self) -> None:
        self.on_data: Optional[DataCallback] = None
        self.on_close: Optional[Callable[[Optional[BaseException]], None]] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    @property
    def description(self) -> str:
        return self.kind

    async def open(self) -> None:
        self._loop = asyncio.get_running_loop()

    async def close(self) -> None:
        pass

    async def write(self, data: bytes) -> None:
        raise NotImplementedError

    def _deliver(self, data: bytes) -> None:
        if self.on_data and self._loop:
            self._loop.call_soon_threadsafe(self.on_data, data)

    def _closed(self, exc: Optional[BaseException] = None) -> None:
        if self.on_close and self._loop:
            self._loop.call_soon_threadsafe(self.on_close, exc)


class _SocketTransport(Transport):
    """Blocking socket + reader thread; works for RFCOMM and TCP alike."""

    def __init__(self) -> None:
        super().__init__()
        self.sock: Optional[socket.socket] = None
        self._reader: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._wlock = asyncio.Lock()

    def _make_socket(self) -> tuple[socket.socket, object]:
        raise NotImplementedError

    async def open(self) -> None:
        await super().open()
        sock, addr = self._make_socket()
        sock.settimeout(self.connect_timeout)
        try:
            await asyncio.get_running_loop().run_in_executor(None, sock.connect, addr)
        except OSError as e:
            sock.close()
            hint = ""
            if self.kind == "rfcomm" and e.errno in (errno.EACCES, errno.EPERM):
                hint = (" (Bluetooth refused the connection. Check that this is the printer's classic address, "
                        "the one it is paired with: dual-mode printers also show up under a second, "
                        "Bluetooth LE address, which 'Find printers' marks as LE. If the address is right, "
                        "remove and re-pair the printer in your Bluetooth settings.)")
            raise TransportError(f"connect to {self.description} failed: {e}{hint}") from e
        sock.settimeout(None)
        self.sock = sock
        self._stop.clear()
        self._reader = threading.Thread(target=self._read_loop, name=f"rtlabel-{self.kind}-rx", daemon=True)
        self._reader.start()

    connect_timeout = 10.0

    def _read_loop(self) -> None:
        exc = None
        try:
            while not self._stop.is_set() and self.sock:
                chunk = self.sock.recv(4096)
                if not chunk:
                    break
                self._deliver(chunk)
        except OSError as e:
            if not self._stop.is_set():
                exc = e
        self._closed(exc)

    async def write(self, data: bytes) -> None:
        if not self.sock:
            raise TransportError("not connected")
        async with self._wlock:
            await asyncio.get_running_loop().run_in_executor(None, self.sock.sendall, data)

    async def close(self) -> None:
        self._stop.set()
        if self.sock:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.sock.close()
            self.sock = None


class RfcommTransport(_SocketTransport):
    kind = "rfcomm"

    def __init__(self, address: str, channel: int = 1) -> None:
        super().__init__()
        self.address, self.channel = address, channel

    @property
    def description(self) -> str:
        return f"rfcomm://{self.address}/{self.channel}"

    def _make_socket(self):
        if not hasattr(socket, "AF_BLUETOOTH"):
            raise TransportError("this Python has no AF_BLUETOOTH support (Linux only); "
                                 "use the serial transport or BLE instead")
        s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        return s, (self.address, self.channel)


class TcpTransport(_SocketTransport):
    kind = "tcp"

    def __init__(self, host: str, port: int) -> None:
        super().__init__()
        self.host, self.port = host, port

    @property
    def description(self) -> str:
        return f"tcp://{self.host}:{self.port}"

    def _make_socket(self):
        return socket.socket(socket.AF_INET, socket.SOCK_STREAM), (self.host, self.port)


class SerialTransport(Transport):
    kind = "serial"

    def __init__(self, port: str, baudrate: int = 115200) -> None:
        super().__init__()
        self.port, self.baudrate = port, baudrate
        self.ser = None
        self._stop = threading.Event()
        self._wlock = asyncio.Lock()

    @property
    def description(self) -> str:
        return f"serial://{self.port}"

    async def open(self) -> None:
        await super().open()
        try:
            import serial  # type: ignore
        except ImportError as e:
            raise TransportError("pyserial is not installed: pip install pyserial") from e
        try:
            self.ser = await asyncio.get_running_loop().run_in_executor(
                None, lambda: serial.Serial(self.port, self.baudrate, timeout=0.2))
        except Exception as e:  # serial.SerialException
            raise TransportError(f"cannot open {self.port}: {e}") from e
        self._stop.clear()
        threading.Thread(target=self._read_loop, name="rtlabel-serial-rx", daemon=True).start()

    def _read_loop(self) -> None:
        exc = None
        try:
            while not self._stop.is_set():
                chunk = self.ser.read(4096)
                if chunk:
                    self._deliver(chunk)
        except Exception as e:
            if not self._stop.is_set():
                exc = e
        self._closed(exc)

    async def write(self, data: bytes) -> None:
        if not self.ser:
            raise TransportError("not connected")
        async with self._wlock:
            await asyncio.get_running_loop().run_in_executor(None, self.ser.write, data)

    async def close(self) -> None:
        self._stop.set()
        if self.ser:
            self.ser.close()
            self.ser = None


class BleTransport(Transport):
    kind = "ble"

    def __init__(self, address: str, chunk: Optional[int] = None) -> None:
        super().__init__()
        self.address = address
        self.chunk = chunk
        self.client = None
        self.flow_events: list[bytes] = []
        self._wlock = asyncio.Lock()

    @property
    def description(self) -> str:
        return f"ble://{self.address}"

    async def open(self) -> None:
        await super().open()
        try:
            from bleak import BleakClient  # type: ignore
        except ImportError as e:
            raise TransportError("bleak is not installed: pip install bleak") from e
        self.client = BleakClient(self.address, disconnected_callback=lambda _c: self._closed(None))
        try:
            await self.client.connect(timeout=15)
            await self.client.start_notify(BLE_NOTIFY, lambda _h, d: self._deliver(bytes(d)))
            try:
                await self.client.start_notify(BLE_FLOW, self._on_flow)
            except Exception as e:  # not all firmwares expose ff03
                log.info("flow-control characteristic unavailable: %s", e)
        except Exception as e:
            hint = ""
            if "not found" in str(e).lower():
                hint = (" (the printer is not advertising over Bluetooth LE right now: check it is on and not "
                        "connected to the phone app or another program; 'Find printers' lists what is advertising)")
            raise TransportError(f"BLE connect to {self.address} failed: {e}{hint}") from e

    def _on_flow(self, _h, data) -> None:
        self.flow_events.append(bytes(data))
        log.debug("ble flow-control: %s", bytes(data).hex(" "))

    async def write(self, data: bytes) -> None:
        if not self.client:
            raise TransportError("not connected")
        size = self.chunk
        if not size:
            char = self.client.services.get_characteristic(BLE_WRITE)
            size = getattr(char, "max_write_without_response_size", 0) or 180
        async with self._wlock:
            for i in range(0, len(data), size):
                await self.client.write_gatt_char(BLE_WRITE, data[i:i + size], response=False)
                await asyncio.sleep(0.005)

    async def close(self) -> None:
        if self.client:
            try:
                await self.client.disconnect()
            finally:
                self.client = None


def make_transport(kind: str, address: str, channel: int = 1, **kw) -> Transport:
    kind = kind.lower()
    if kind in ("rfcomm", "spp", "classic"):
        return RfcommTransport(address, channel)
    if kind == "serial":
        return SerialTransport(address, kw.get("baudrate", 115200))
    if kind == "ble":
        return BleTransport(address)
    if kind == "tcp":
        host, _, port = address.rpartition(":")
        return TcpTransport(host or "127.0.0.1", int(port or 9100))
    raise ValueError(f"unknown transport {kind!r}")


async def scan(timeout: float = 6.0) -> list[dict]:
    """Discover nearby printers: BLE scan (if bleak is installed) + paired Classic devices
    known to BlueZ (via ``bluetoothctl``)."""
    found: dict[str, dict] = {}
    try:
        from bleak import BleakScanner  # type: ignore
        devices = await BleakScanner.discover(timeout=timeout, return_adv=True)
        for addr, (dev, adv) in devices.items():
            name = dev.name or adv.local_name or ""
            uuids = [u.lower() for u in (adv.service_uuids or [])]
            found[addr] = {"address": addr, "name": name, "transport": "ble", "rssi": adv.rssi,
                           "service_uuids": uuids,
                           "manufacturer_data": {str(k): v.hex() for k, v in adv.manufacturer_data.items()},
                           "likely_printer": _looks_like_printer(name) or BLE_SERVICE in uuids}
    except ImportError:
        pass
    except Exception as e:
        log.warning("BLE scan failed: %s", e)
    try:
        # Discover unpaired classic devices too: BlueZ only lists devices it has seen recently
        # (unpaired ones expire about 30 s after discovery stops), and the LE scan above can't
        # see classic-only devices.
        await _bluetoothctl_discover(timeout)
        for addr, name in await _bluetoothctl_devices():
            info = await _bluetoothctl_info(addr)
            entry = found.get(addr, {"address": addr, "name": name})
            uuids = info.get("uuids", [])
            # BlueZ lists every device it has seen, classic and LE. Only a classic device with the
            # Serial Port profile can be reached over RFCOMM; an LE-only address (dual-mode
            # printers advertise a second one) is for the BLE transport.
            le_only = SPP_UUID not in uuids and (
                BLE_SERVICE in uuids or info.get("address_type") == "random"
                or entry.get("transport") == "ble"                       # seen advertising over LE
                or (name or entry.get("name") or "").upper().endswith(("-BLE", "_BLE", " BLE")))
            entry.update({"name": entry.get("name") or name,
                          "transport": "ble" if le_only else "rfcomm",
                          "paired": info.get("paired", False),
                          "likely_printer": _looks_like_printer(name) or entry.get("likely_printer", False)})
            found[addr] = entry
    except (FileNotFoundError, asyncio.TimeoutError, OSError):
        pass
    return sorted(found.values(), key=lambda d: (not d.get("likely_printer"), d.get("name") or "~"))


SPP_UUID = "00001101-0000-1000-8000-00805f9b34fb"


async def _bluetoothctl(*args: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        "bluetoothctl", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await asyncio.wait_for(proc.communicate(), 5)
    return out.decode(errors="replace")


async def _bluetoothctl_discover(seconds: float) -> None:
    try:
        proc = await asyncio.create_subprocess_exec(
            "bluetoothctl", "--timeout", str(max(3, int(seconds))), "scan", "on",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await asyncio.wait_for(proc.wait(), seconds + 5)
    except asyncio.TimeoutError:
        proc.kill()


async def _bluetoothctl_devices() -> list[tuple[str, str]]:
    out = []
    for line in (await _bluetoothctl("devices")).splitlines():
        parts = line.split(" ", 2)
        if len(parts) >= 2 and parts[0] == "Device":
            out.append((parts[1], parts[2] if len(parts) > 2 else ""))
    return out


async def _bluetoothctl_info(addr: str) -> dict:
    """Parse ``bluetoothctl info``: paired flag, address type and service UUIDs."""
    info: dict = {"uuids": []}
    try:
        text = await _bluetoothctl("info", addr)
    except (asyncio.TimeoutError, OSError):
        return info
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("Paired:"):
            info["paired"] = line.split(":", 1)[1].strip() == "yes"
        elif line.startswith("AddressType:"):
            info["address_type"] = line.split(":", 1)[1].strip()
        elif line.startswith("UUID:") and "(" in line:
            info["uuids"].append(line.rsplit("(", 1)[1].rstrip(")").strip().lower())
    return info


def _looks_like_printer(name: str) -> bool:
    n = (name or "").upper()
    return any(n.startswith(p) for p in ("TM95", "TD210", "TH110", "R5", "R22", "R26", "RONGTA"))
