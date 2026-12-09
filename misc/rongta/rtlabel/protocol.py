"""Wire protocol for Rongta "RT" label printers (TM95 / TD210 / TH110 tape family).

Reverse engineered from the official RONGTA Android app (com.rongta.pn81 v3.1.9,
native ``librt_printer_sdk.so``). See ``docs/PROTOCOL.md`` for the full write-up.

Frame layout (host -> printer and printer -> host are identical)::

    A3 1E | odm | flags | len:u16le | payload[len] | crc32:u32le

    payload = status | group | sub | dlen:u16le | data[dlen]

* ``odm`` is the "ODM printer type"; the app uses 0x1C for the TM95/TD210/TH110.
* ``flags`` high nibble = encryption type (2 = AES, only used by ODM 0xA3).
* ``status`` is 0x11 for host requests (0x10 for image data packets);
  printer replies use 0x21 for success.
* ``crc32`` is ``zlib.crc32(payload, 0x76953521)`` (seed +0x30000 for ODM 0x1F).
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
import zlib
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Iterable, Iterator, Optional

MAGIC = b"\xA3\x1E"
ODM_TAPE = 0x1C          # TM95 / TD210 / TH110 (DeviceModel.TapeModels)
CRC_SEED = 0x76953521
AUTH_SALT = b"D932A43C3084B1D3"

STATUS_REQUEST = 0x11
STATUS_DATA = 0x10
STATUS_OK = 0x21
STATUS_ERROR = 0x22


class Cmd(IntEnum):
    """(group << 8) | sub, as in the app's ``FunCodeEnum``."""

    # group 1: system
    PROTOCOL_INFO = 0x0101          # -> {"pVer","pAlgo","pBuffLength"}
    AUTH_MD5 = 0x0102               # data = md5(sn + salt)[8:24] as ascii hex
    DEV_INFO = 0x0103               # -> {"DevName","Firmware","HWVer","SN","Manufacturer"}
    DEV_PRODUCT_MODEL = 0x0104      # -> {"devProdType","supportPaperSize","dpi","widthMaxDot"}
    ADJUST_WIDE_MAX_DOT = 0x0105
    DEV_SN = 0x0106                 # -> {"sn"}
    SET_DEV_SN = 0x0107
    DEV_NAME = 0x0108
    SET_DEV_NAME = 0x0109
    HARDWARE_INFO = 0x010A
    SOFTWARE_VER = 0x010B
    POWER_OFF_TIME = 0x010C
    SET_POWER_OFF_TIME = 0x010D
    BATTERY = 0x010E                # -> {"batteryVoltage","batteryPercent","batteryState"}
    PUT_BAT_VOL = 0x010F
    TEMPERATURE = 0x0110
    PRINT_STATUS_PUSH = 0x0112      # unsolicited, -> {"printStatus"}
    PRINT_STATUS = 0x0113           # -> {"printStatus"}
    RESET = 0x0114
    SLEEP = 0x0115
    POWER_OFF = 0x0116
    HANDSHAKE_NONCE = 0x0117        # -> {"shakeCode","md5","sn","authCode"}
    RESTORE_FACTORY = 0x0118
    SET_UTC_TIME = 0x0119
    APP_CONNECTED = 0x011E
    MEMORY = 0x011F
    OTA_PATH = 0x0123
    # group 4: bluetooth module
    BT_NAME = 0x0401
    BT_MAC = 0x0403
    BT_VERSION = 0x0409
    # group 5: thermal print engine
    COLOR_SUPPORT = 0x0501
    HEAT_DENSITY = 0x0503
    SET_HEAT_DENSITY = 0x0504
    PRINT_SPEED = 0x0506
    SET_PRINT_SPEED = 0x0507
    MOVE_PAPER = 0x0508
    SELF_TEST_PAGE = 0x0509
    IMAGE_START = 0x050B
    IMAGE_END = 0x050C
    IMAGE_DATA = 0x050D
    IMAGE_TREE = 0x050E
    ENGINE_TYPE = 0x050F
    PAPER_TYPE = 0x0510
    SET_PAPER_TYPE = 0x0511
    LEARN_TAG_PAPER = 0x0512
    TOTAL_MILEAGE = 0x0517
    STOP_PRINT = 0x051A
    SET_FEEDBACK_LENGTH = 0x051B
    FEEDBACK_LENGTH = 0x051C
    PRINT_TASK_STATE = 0x051F
    ENABLE_PRINT_STATE = 0x0520
    SILENT_PRINT_MODE = 0x0523
    CUTTING = 0x0524                # "Enable Cutting" in the app; reply getManualCuttingAlert "1"/"0"
    SET_CUTTING = 0x0525            # data = 1 on / 0 off; reply "0" = refused (device Label margin = Chain)
    CANVAS_SHIFT = 0x0526
    SET_CANVAS_SHIFT = 0x0527
    PRINT_MODE = 0x0528
    SET_PRINT_MODE = 0x0529

    @property
    def group(self) -> int:
        return self >> 8

    @property
    def sub(self) -> int:
        return self & 0xFF


#: ``printStatus`` bit field (com.rt.utils.PrinterStatusPareseUtils)
STATUS_BITS = {
    0x00001: "cover_open",
    0x00002: "out_of_paper",
    0x00004: "paper_jam",
    0x00008: "overheating",
    0x00010: "no_cartridge",
    0x00020: "high_voltage",
    0x00040: "low_voltage",
    0x00080: "printing",
    0x00100: "cutter_error",
    0x00200: "font_memory_error",
    0x00400: "psram_error",
    0x00800: "paper_not_learned",
    0x01000: "about_to_shut_down",
    0x02000: "shutting_down",
    0x04000: "black_mark_error",
    0x08000: "nfc_error",
    0x10000: "cover_not_learned",
    0x20000: "encoder_error",
    0x40000: "ink_tank_error",
}

#: Density presets used by the app (``Density`` enum): "level,value"
DENSITY_PRESETS = {"light": (8, 0), "normal": (8, 8), "dark": (8, 15)}


#: Tag names for replies the TH110 sends as TLV (tag:u8, len:u16le, value).
#: Confirmed on a TH110 (firmware V1.00 260129); names follow the app's JSON keys.
TLV_KEYS = {
    0x0101: {1: "pVer", 2: "pAlgo", 3: "pBuffLength"},
    0x0104: {1: "devProdType", 2: "supportPaperSize", 3: "dpi", 4: "widthMaxDot"},
    0x0117: {1: "shakeCode", 2: "md5", 3: "sn", 4: "authCode"},
    0x010E: {1: "battery_1", 2: "battery_2", 3: "battery_3"},   # meaning not confirmed yet
    0x0112: {1: "printStatus", 2: "status_2"},
    0x0113: {1: "printStatus", 2: "status_2"},
    0x0524: {1: "getManualCuttingAlert"},
    0x0525: {1: "setManualCuttingAlert"},
    0x050F: {1: "engineType", 2: "printHead"},          # 2, "ETG12B-6523" on a TH110
    0x0526: {1: "shift_1", 2: "shift_2", 3: "shift_3", 4: "shift_4", 5: "shift_5", 6: "shift_6"},
}
#: Fixed-layout binary replies (seen on a TH110, firmware V1.00 260129)
RAW_REPLIES = {
    0x0524: lambda d: {"getManualCuttingAlert": d[0]} if d else None,          # 00 = off
    0x0525: lambda d: {"setManualCuttingAlert": d[0]} if d else None,
    0x0503: lambda d: {"level": d[0], "value": d[1]} if len(d) >= 2 else None,   # 08 08 = "normal"
    0x0506: lambda d: {"speed": d[0]} if d else None,
    0x0510: lambda d: {"paperType": d[0], "raw": d.hex(" ")} if d else None,    # 00 = continuous
    0x051C: lambda d: {"feedbackLength": int.from_bytes(d[:2], "little")} if len(d) >= 2 else None,
    0x0517: lambda d: {"totalMileage": int.from_bytes(d[:4], "little")} if len(d) >= 4 else None,
    # RT_TP_GET_ENABLE_PRINT_STATE: the app asks before every label and waits while it is 2 (busy)
    0x0520: lambda d: {"printerBusyState": d[0]} if d else None,
}

#: Replies that carry a bare ASCII string
ASCII_REPLIES = {0x0106: "sn", 0x0108: "name"}


def decode_tlv(data: bytes) -> Optional[list[tuple[int, bytes]]]:
    """Split ``tag len:u16le value`` records; None if the bytes are not clean TLV."""
    out, i = [], 0
    while i < len(data):
        if i + 3 > len(data):
            return None
        tag, n = data[i], struct.unpack_from("<H", data, i + 1)[0]
        if tag == 0 or i + 3 + n > len(data):
            return None
        out.append((tag, data[i + 3:i + 3 + n]))
        i += 3 + n
    return out or None


def _tlv_value(v: bytes):
    if v and all(32 <= c < 127 for c in v) and len(v) > 4:
        return v.decode()
    if len(v) <= 4:
        return int.from_bytes(v, "little")
    try:
        return v.decode()
    except UnicodeDecodeError:
        return v.hex()


def decode_status_bits(value: int) -> list[str]:
    return [name for bit, name in STATUS_BITS.items() if value & bit]


def crc32(payload: bytes, odm: int = ODM_TAPE) -> int:
    seed = CRC_SEED + (0x30000 if odm == 0x1F else 0)
    return zlib.crc32(payload, seed) & 0xFFFFFFFF


def build_frame(cmd: int, data: bytes = b"", *, status: int = STATUS_REQUEST,
                flags: int = 0x00, odm: int = ODM_TAPE) -> bytes:
    """Build one frame. ``cmd`` is (group << 8) | sub."""
    if len(data) > 0xFFFF - 5:
        raise ValueError("data too long for one frame")
    payload = bytes((status, cmd >> 8, cmd & 0xFF)) + struct.pack("<H", len(data)) + data
    head = MAGIC + bytes((odm, flags)) + struct.pack("<H", len(payload))
    return head + payload + struct.pack("<I", crc32(payload, odm))


# --- command builders (byte-exact with the native SDK for ODM 0x1C) ---------------

def query(cmd: int, odm: int = ODM_TAPE) -> bytes:
    """getCommandPackage(): a request without arguments."""
    return build_frame(cmd, odm=odm)


def command_with_data(cmd: int, data: bytes, odm: int = ODM_TAPE) -> bytes:
    """getCommandPackageWithData(): generic request with a payload (flags=0x10)."""
    return build_frame(cmd, data, flags=0x10, odm=odm)


def protocol_request(odm: int = ODM_TAPE) -> bytes:
    """First thing the app sends after the socket opens (NativeApis.getProtocolData)."""
    return query(Cmd.PROTOCOL_INFO, odm) + query(Cmd.DEV_SN, odm) + query(Cmd.DEV_INFO, odm)


def auth_digest(sn: str) -> bytes:
    """md5(sn + salt) as the 16 middle hex chars (getMD5 in the native lib)."""
    return hashlib.md5(sn.encode() + AUTH_SALT).hexdigest()[8:24].encode()


def handshake_request(sn: str, nonce: Optional[bytes] = None, odm: int = ODM_TAPE) -> bytes:
    """Second message of the connect sequence (NativeApis.getShakeData)."""
    if nonce is None:
        nonce = os.urandom(8).hex().encode()
    if len(nonce) != 16:
        raise ValueError("nonce must be 16 ascii hex chars")
    return (query(Cmd.DEV_PRODUCT_MODEL, odm)
            + build_frame(Cmd.AUTH_MD5, auth_digest(sn), odm=odm)
            + build_frame(Cmd.HANDSHAKE_NONCE, b"\x01\x10\x00" + nonce, odm=odm)
            + query(Cmd.BATTERY, odm))


def app_connected(odm: int = ODM_TAPE) -> bytes:
    return build_frame(Cmd.APP_CONNECTED, b"\x01", odm=odm)


def set_density(level: int, value: Optional[int] = None, odm: int = ODM_TAPE) -> bytes:
    """setPrinterPrintDarknessData("level,value") — app presets are 8,0 / 8,8 / 8,15."""
    clamp = lambda v: v if 0 <= v < 16 else 15
    data = bytes((0, clamp(level), 0)) if value is None else bytes((3, clamp(level), clamp(value)))
    return build_frame(Cmd.SET_HEAT_DENSITY, data, odm=odm)


def set_cutting(enabled: bool, odm: int = ODM_TAPE) -> bytes:
    """setPrinterPrintManualCuttingAlertData(1/0): the app's "Enable Cutting" switch."""
    return build_frame(Cmd.SET_CUTTING, bytes((1 if enabled else 0,)), odm=odm)


def set_speed(speed: int, odm: int = ODM_TAPE) -> bytes:
    return build_frame(Cmd.SET_PRINT_SPEED, bytes((speed & 0xFF,)), odm=odm)


def set_paper_type(kind: int, odm: int = ODM_TAPE) -> bytes:
    """0 = continuous, 1 = gap, 2 = black mark."""
    if not 0 <= kind < 3:
        raise ValueError("paper type must be 0..2")
    return build_frame(Cmd.SET_PAPER_TYPE, bytes((kind,)), odm=odm)


def feed(dots: int, direction: int = 1, odm: int = ODM_TAPE) -> bytes:
    """setPrinterPrintFeedData("dir,len"): dir 1 = forward, 2 = backward."""
    if direction not in (1, 2):
        raise ValueError("direction must be 1 (forward) or 2 (backward)")
    return build_frame(Cmd.MOVE_PAPER, bytes((direction,)) + struct.pack("<H", dots & 0xFFFF), odm=odm)


# --- RX ---------------------------------------------------------------------------

@dataclass
class Frame:
    odm: int
    flags: int
    status: int
    group: int
    sub: int
    data: bytes
    crc_ok: bool = True
    raw: bytes = b""

    @property
    def cmd(self) -> int:
        return (self.group << 8) | self.sub

    @property
    def name(self) -> str:
        try:
            return Cmd(self.cmd).name
        except ValueError:
            return f"0x{self.group:02X}{self.sub:02X}"

    @property
    def ok(self) -> bool:
        return self.status == STATUS_OK

    def json(self) -> Optional[dict]:
        text = self.data.split(b"\0", 1)[0].strip()
        if text[:1] != b"{":
            return None
        try:
            return json.loads(text.decode("utf-8", "replace"))
        except ValueError:
            return None

    def fields(self) -> Optional[dict]:
        """Reply contents as a dict, whichever encoding the firmware used (JSON, TLV, ASCII)."""
        j = self.json()
        if j is not None:
            return j
        if not self.data:
            return None
        if self.cmd in RAW_REPLIES:
            r = RAW_REPLIES[self.cmd](self.data)
            if r is not None:
                return r
        if self.cmd in ASCII_REPLIES:
            return {ASCII_REPLIES[self.cmd]: self.data.split(b"\0", 1)[0].decode("utf-8", "replace").strip()}
        recs = decode_tlv(self.data)
        if recs is None:
            return None
        names = TLV_KEYS.get(self.cmd, {})
        out = {names.get(t, f"tag{t}"): _tlv_value(v) for t, v in recs}
        if self.cmd == 0x0526:      # canvas shift values are signed (fb ff = -5)
            out = {k: (v - 0x10000 if isinstance(v, int) and v >= 0x8000 else v) for k, v in out.items()}
        return out

    def describe(self) -> dict:
        d = {"cmd": self.name, "group": self.group, "sub": self.sub, "status": f"0x{self.status:02X}",
             "len": len(self.data), "crc_ok": self.crc_ok}
        if self.data:
            d["hex"] = self.data[:256].hex(" ")
            f = self.fields()
            if f is not None:
                d["json"] = f
        return d


def parse_payload(payload: bytes) -> tuple[int, int, int, bytes]:
    if len(payload) < 5:
        return (payload[0] if payload else 0), 0, 0, b""
    status, group, sub, dlen = struct.unpack_from("<BBBH", payload)
    return status, group, sub, payload[5:5 + dlen]


class FrameParser:
    """Incremental decoder, tolerant to garbage between frames."""

    MAX_LEN = 0x802  # same limit as HAL_RT_Packet_Decode

    def __init__(self, odm: Optional[int] = None, max_len: int = MAX_LEN):
        self.odm = odm
        self.max_len = max_len
        self.buf = bytearray()

    def feed(self, chunk: bytes) -> Iterator[Frame]:
        self.buf += chunk
        while True:
            i = self.buf.find(MAGIC)
            if i < 0:
                del self.buf[:-1]
                return
            if i:
                del self.buf[:i]
            if len(self.buf) < 6:
                return
            odm, flags, length = self.buf[2], self.buf[3], struct.unpack_from("<H", self.buf, 4)[0]
            if (self.odm is not None and odm != self.odm) or length > self.max_len:
                del self.buf[:1]
                continue
            total = 6 + length + 4
            if len(self.buf) < total:
                return
            raw = bytes(self.buf[:total])
            del self.buf[:total]
            payload = raw[6:6 + length]
            crc_ok = struct.unpack_from("<I", raw, 6 + length)[0] == crc32(payload, odm)
            status, group, sub, data = parse_payload(payload)
            yield Frame(odm, flags, status, group, sub, data, crc_ok, raw)


def iter_frames(blob: bytes) -> list[Frame]:
    """Parse a byte string containing whole frames (also handy for host->printer captures)."""
    return list(FrameParser(max_len=0xFFFF).feed(blob))
