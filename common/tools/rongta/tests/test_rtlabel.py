import asyncio
import json
import random
import struct

import pytest

from rtlabel import protocol as P
from rtlabel.huffman import build_tree, decode_bag, image_frames, max_data_per_packet, rebuild_tree
from rtlabel.mock import MockPrinter
from rtlabel.printer import Printer
from rtlabel.protocol import Cmd
from rtlabel.render import CODE128, code128_values, render_label, render_text
from rtlabel.transport import TcpTransport


# --- framing: byte-exact against the native HAL_RT_Protocol_PacketBuid --------------

def native_crc_state_reference(payload: bytes) -> int:
    """The native code starts CRC'ing payload[0] from the precomputed state 0x896ACADE."""
    from zlib import crc32
    return crc32(payload, 0x896ACADE ^ 0xFFFFFFFF)


def test_frame_layout():
    f = P.query(Cmd.BATTERY)
    assert f[:4] == bytes([0xA3, 0x1E, 0x1C, 0x00])
    assert struct.unpack_from("<H", f, 4)[0] == 5           # payload length = dlen + 5
    assert f[6:11] == bytes([0x11, 0x01, 0x0E, 0x00, 0x00])
    assert struct.unpack_from("<I", f, 11)[0] == native_crc_state_reference(f[6:11])
    assert len(f) == 15


def test_command_with_data_sets_flag_nibble():
    f = P.command_with_data(Cmd.SET_DEV_NAME, b"abc")
    assert f[3] == 0x10 and f[6:11] == bytes([0x11, 0x01, 0x09, 0x03, 0x00]) and f[11:14] == b"abc"


def test_settings_payloads():
    assert P.iter_frames(P.set_density(8, 15))[0].data == bytes([3, 8, 15])
    assert P.iter_frames(P.set_density(8))[0].data == bytes([0, 8, 0])
    assert P.iter_frames(P.feed(80))[0].data == bytes([1, 80, 0])
    assert P.iter_frames(P.set_speed(3))[0].data == bytes([3])


def test_handshake_sequence():
    frames = P.iter_frames(P.protocol_request())
    assert [f.cmd for f in frames] == [Cmd.PROTOCOL_INFO, Cmd.DEV_SN, Cmd.DEV_INFO]
    frames = P.iter_frames(P.handshake_request("ABC123", nonce=b"0123456789abcdef"))
    assert [f.cmd for f in frames] == [Cmd.DEV_PRODUCT_MODEL, Cmd.AUTH_MD5, Cmd.HANDSHAKE_NONCE, Cmd.BATTERY]
    import hashlib
    assert frames[1].data == hashlib.md5(b"ABC123D932A43C3084B1D3").hexdigest()[8:24].encode()
    assert frames[2].data == b"\x01\x10\x00" + b"0123456789abcdef"


def test_parser_handles_garbage_and_splits():
    blob = b"\x00\xff" + P.query(Cmd.BATTERY) + b"\xA3" + P.set_density(8, 8)
    parser = P.FrameParser()
    out = []
    for i in range(0, len(blob), 3):
        out += list(parser.feed(blob[i:i + 3]))
    assert [f.cmd for f in out] == [Cmd.BATTERY, Cmd.SET_HEAT_DENSITY]
    assert all(f.crc_ok for f in out)


# --- huffman ---------------------------------------------------------------------------

def test_tree_single_symbol_gets_dummy_leaf():
    t = build_tree(bytes(100))
    assert t.leaves == 2 and sorted(t.codes) == [0, 1]
    t = build_tree(b"\xff" * 10)
    assert sorted(t.codes) == [0xFE, 0xFF]


def test_tree_codes_are_prefix_free_and_optimal_shape():
    data = bytes(random.Random(3).choice([0, 0, 0, 0, 255, 255, 15, 240, 7]) for _ in range(5000))
    t = build_tree(data)
    codes = ["".join(map(str, c)) for c in t.codes.values()]
    assert not any(a != b and b.startswith(a) for a in codes for b in codes)
    assert len(t.codes[0]) == min(len(c) for c in t.codes.values())


def _random_raster(w, h, seed):
    rnd = random.Random(seed)
    rb = w // 8
    out = bytearray()
    for y in range(h):
        row = bytearray(rb)
        if h // 6 < y < h - h // 6:
            for x in range(1, rb - 1):
                row[x] = rnd.choice([0, 0, 0xFF, 0x0F, 0xF0, 0x3C, rnd.randrange(256)])
        out += row
    return bytes(out)


@pytest.mark.parametrize("max_frame", [128, 256, 512, 1024, 3000])
@pytest.mark.parametrize("w,h", [(96, 300), (96, 1), (64, 777), (384, 120)])
def test_image_roundtrip(max_frame, w, h):
    if max_frame < 256 and w > 96:
        pytest.skip("one row's tree cannot fit such a small frame (the native SDK would loop)")
    raster = _random_raster(w, h, max_frame + w + h)
    frames = image_frames(raster, w, h, max_frame)
    assert max(len(f) for f in frames) <= max(max_frame, 26 + 10 * (w // 8) + 1)
    parsed = P.iter_frames(b"".join(frames))
    assert parsed[0].cmd == Cmd.IMAGE_START and parsed[-1].cmd == Cmd.IMAGE_END
    out, tree = bytearray(), None
    for f in parsed:
        assert f.crc_ok
        if f.cmd == Cmd.IMAGE_TREE:
            tree = rebuild_tree(f.data)
        elif f.cmd == Cmd.IMAGE_DATA:
            idx, rest, mark, rb = struct.unpack_from("<HHBH", f.data)
            assert mark == 0x11 and rb == w // 8 and rest == len(f.data) - 4
            assert f.status == P.STATUS_DATA
            out += decode_bag(tree, f.data[11:])
    assert bytes(out) == raster


def test_packet_size_formula():
    assert max_data_per_packet(12, 512) == (512 - 36) // 12 * 12
    assert max_data_per_packet(48, 40) == 480


# --- rendering ----------------------------------------------------------------------------

def test_code128_table_and_checksum():
    assert len(set(CODE128)) == 107 and all(sum(map(int, p)) == 11 for p in CODE128[:106])
    # IDAutomation worked example (set B): "1-X7VQBT" -> 80
    assert code128_values("1-X7VQBT")[-2] == 80
    # digit runs switch to set C: start C, pairs, checksum, stop
    assert code128_values("123456") == [105, 12, 34, 56, (105 + 12 + 68 + 168) % 103, 106]


def test_render_geometry():
    r = render_label({"tape_mm": 12, "length_mm": 40, "elements": [{"type": "text", "text": "Hi"}]}, 96)
    assert r.design.size == (320, 96) and r.raster.size == (96, 320)
    assert r.band == (8, 88)
    raw = r.raster_bytes()
    assert len(raw) == 96 // 8 * 320 and any(raw)
    # nothing outside the printable band (raster columns 0-7 and 88-95 stay white)
    for y in range(320):
        row = raw[y * 12:(y + 1) * 12]
        assert row[0] == 0 and row[11] == 0


# --- end to end against the mock printer ---------------------------------------------------

def test_end_to_end_with_mock(tmp_path):
    async def run():
        mock = MockPrinter(head_dots=96, max_frame=384, out_dir=tmp_path)
        server = await mock.serve("127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        p = Printer(TcpTransport("127.0.0.1", port))
        state = await p.connect(timeout=3)
        assert state["authenticated"] is True and mock.authed is True
        assert state["max_frame"] == 384 and state["head_dots"] == 96 and state["status"] == []
        assert state["info"]["sn"] == "TH110MOCK0001"
        assert state["model"]["id"] == "TH110"
        r = render_label({"tape_mm": 12, "elements": [{"type": "text", "text": "Mock"}]}, p.head_dots)
        res = await p.print_raster(r.raster_bytes(), r.width, r.height, density=(8, 8))
        assert res["frames"] >= 3
        await asyncio.sleep(0.2)
        assert mock.density == bytes([3, 8, 8])
        assert mock.prints[-1]["raster"] == r.raster_bytes()
        assert any(f.cmd == Cmd.APP_CONNECTED for f in mock.received)
        await p.disconnect()
        server.close()
    asyncio.run(run())
    assert list(tmp_path.glob("print-*.png"))


def test_model_detection():
    from rtlabel import models
    assert models.detect("TH110_1A2B").id == "TH110"
    assert models.detect("TM95").id == "TM95"
    assert models.detect(None, "TD210-ABC").id == "TD210"
    assert models.get("th110").min_length_mm == 30
    assert models.MODELS["TH110"].matches("TH110 Printer") and not models.MODELS["TH110"].matches("XTH110")


def test_auto_length_respects_minimum():
    r = render_label({"tape_mm": 12, "elements": [{"type": "text", "text": "A"}]}, 96)
    assert r.length_mm == 30
    r = render_label({"tape_mm": 12, "length_mm": 20, "elements": [{"type": "text", "text": "A"}]}, 96)
    assert any("shorter than 30" in w for w in r.warnings)


# --- replies captured from a real TH110 (firmware V1.00 260129) ----------------------

TH110_REPLIES = {
    Cmd.PROTOCOL_INFO: "01 02 00 1a 00 02 02 00 00 00 03 02 00 02 08",
    Cmd.DEV_SN: "41 35 32 35 35 31 35 30 30 30 30 36 35 32 35 32 31",
    Cmd.DEV_PRODUCT_MODEL: "01 01 00 02 02 01 00 01 03 02 00 cb 00 04 02 00 60 00",
    Cmd.BATTERY: "01 02 00 06 00 02 02 00 e8 03 03 01 00 00",
    Cmd.PRINT_STATUS: "01 04 00 80 00 00 00 02 01 00 00",
}


def _reply(cmd, hexdata):
    return P.iter_frames(P.build_frame(cmd, bytes.fromhex(hexdata), status=P.STATUS_OK))[0]


def test_th110_tlv_replies():
    f = {c: _reply(c, h).fields() for c, h in TH110_REPLIES.items()}
    assert f[Cmd.PROTOCOL_INFO] == {"pVer": 26, "pAlgo": 0, "pBuffLength": 2050}
    assert f[Cmd.DEV_SN] == {"sn": "A5255150000652521"}
    assert f[Cmd.DEV_PRODUCT_MODEL] == {"devProdType": 2, "supportPaperSize": 1, "dpi": 203, "widthMaxDot": 96}
    assert f[Cmd.PRINT_STATUS]["printStatus"] == 0x80


def test_printer_state_from_th110_replies():
    class Null:
        on_data = on_close = None
        description = "null"
    p = Printer(Null())
    for c, h in TH110_REPLIES.items():
        p._handle(_reply(c, h))
    st = p.state()
    assert st["max_frame"] == 2050 and st["head_dots"] == 96 and st["dpi"] == 203
    assert p.info["sn"] == "A5255150000652521"
    assert st["status"] == ["printing"]
    p._handle(_reply(Cmd.PRINT_STATUS, "01 04 00 00 00 00 00 02 01 00 00"))
    assert p.state()["status"] == []


def test_cutting_switch_with_mock():
    async def run():
        mock = MockPrinter()
        server = await mock.serve("127.0.0.1", 0)
        p = Printer(TcpTransport("127.0.0.1", server.sockets[0].getsockname()[1]))
        await p.connect(timeout=3)
        assert await p.get_cutting() is False
        assert P.iter_frames(P.set_cutting(False))[0].data == b"\x00"
        assert await p.set_cutting(False) == {"accepted": True, "cutting": False}
        mock.chain_margin = True
        res = await p.set_cutting(True)
        assert res["accepted"] is False and res["cutting"] is False
        settings = await p.read_settings()
        assert "CUTTING" in settings
        await p.disconnect()
        server.close()
    asyncio.run(run())


# --- physical tape prediction (TH110 manual 6.5 / 6.8 + measured print) ---------------

from rtlabel.tape import FEED_MM, layout


def test_tape_single_copy_matches_test_print():
    t = layout(60, 1, "medium", cutting=False)
    assert [s.kind for s in t.segments] == ["waste", "label"]
    assert t.segments[0].mm == FEED_MM == 24 and t.segments[1].mark
    assert [c.how for c in t.cuts] == ["end", "mark"] and t.confirmed
    assert (t.total_mm, t.waste_mm) == (84, 24)


def test_tape_copies_cutting_off_vs_on():
    off = layout(60, 3, "medium", cutting=False)
    on = layout(60, 3, "medium", cutting=True)
    assert off.waste_mm == 72 and on.waste_mm == 72     # every app job feeds 24 mm (seen on a TH110)
    assert [c.how for c in on.cuts] == ["pause", "end"] * 3
    assert not any(s.mark for s in on.segments)
    assert [c.copy for c in off.cuts] == [1, 1, 2, 2, 3, 3]


def test_tape_chain():
    t = layout(40, 3, "chain")
    assert [s.kind for s in t.segments] == ["waste", "label", "label", "label"]
    assert [c.how for c in t.cuts] == ["end", "trim", "guide", "guide"] and t.pieces == 3
    assert layout(40, 3, "chain", cut_chain=False).pieces == 1
    assert layout(40, 2, "chain", cutting=True).warnings


def test_tape_wide_keeps_lead_on_label():
    t = layout(30, 2, "wide")
    assert [s.kind for s in t.segments] == ["lead", "label", "lead", "label"] and t.waste_mm == 0


def test_th110_settings_replies():
    replies = {Cmd.CUTTING: ("00", {"getManualCuttingAlert": 0}),
               Cmd.HEAT_DENSITY: ("08 08", {"level": 8, "value": 8}),
               Cmd.PRINT_SPEED: ("05", {"speed": 5}),
               Cmd.FEEDBACK_LENGTH: ("00 00", {"feedbackLength": 0}),
               Cmd.TOTAL_MILEAGE: ("03 00 00 00", {"totalMileage": 3}),
               Cmd.ENGINE_TYPE: ("01 01 00 02 02 0b 00 45 54 47 31 32 42 2d 36 35 32 33",
                                 {"engineType": 2, "printHead": "ETG12B-6523"})}
    for cmd, (h, want) in replies.items():
        assert _reply(cmd, h).fields() == want
    shift = _reply(Cmd.CANVAS_SHIFT, "01 02 00 00 00 02 02 00 05 00 03 02 00 fb ff 04 02 00 00 00 05 02 00 00 00 06 02 00 00 00").fields()
    assert shift["shift_2"] == 5 and shift["shift_3"] == -5
    assert _reply(Cmd.PAPER_TYPE, "00 00 00").fields()["paperType"] == 0


# --- label-maker font preset ------------------------------------------------------------

def test_labelmaker_font_is_bundled():
    from rtlabel.render import BUNDLED_FONTS, resolve_font_path
    assert resolve_font_path("labelmaker", bold=True).startswith(BUNDLED_FONTS)
    assert resolve_font_path("labelmaker").endswith("LiberationSans-Regular.ttf")


def test_letter_spacing_widens_text():
    from rtlabel.render import render_text
    base = {"type": "text", "text": "FAMILY RM", "font": "sans", "size": 30}
    w0 = render_text(base, 80, None).width
    w4 = render_text({**base, "letter_spacing": 4}, 80, None).width
    assert w4 - w0 == 4 * (len("FAMILY RM") - 1)


def test_labelmaker_uniform_size_one_vs_two_lines():
    from rtlabel.render import _draw_block, load_font, render_text
    one = render_text({"text": "RANGE", "font": "labelmaker", "bold": True}, 80, None)
    two = render_text({"text": "FAMILY RM\nFAMILY RM FLR", "font": "labelmaker", "bold": True}, 80, None)
    def ink_h(im):
        from PIL import ImageOps
        b = ImageOps.invert(im).getbbox(); return b[3] - b[1]
    h1, h2 = ink_h(one), ink_h(two)
    assert h1 < h2 * 0.5          # single line keeps the two-line text size
    big = render_text({"text": "RANGE", "font": "labelmaker", "bold": True, "uniform": False}, 80, None)
    assert ink_h(big) > h1 * 1.5


# --- symbols and version ------------------------------------------------------------------

def test_symbol_tokens_and_rendering():
    import xml.dom.minidom
    from PIL import ImageOps
    from rtlabel.symbols import SYMBOLS, Symbol, catalog, render_symbol, split_runs
    runs = split_runs("{duplex} KIT {nope} {gfci}")
    assert isinstance(runs[0], Symbol) and runs[0].id == "duplex"
    assert runs[1] == " KIT {nope} " and runs[2].id == "gfci"
    for sym in SYMBOLS.values():
        im = render_symbol(sym, 32)
        assert ImageOps.invert(im).getbbox(), sym.id          # draws something
        xml.dom.minidom.parseString(catalog()["symbols"][list(SYMBOLS).index(sym.id)]["svg"])
    with_sym = render_text({"text": "{duplex} RCT", "font": "labelmaker", "size": 30}, 80, None)
    plain = render_text({"text": "RCT", "font": "labelmaker", "size": 30}, 80, None)
    assert with_sym.width > plain.width + 30


def test_version_endpoint_and_page():
    from starlette.testclient import TestClient
    from rtlabel import __version__
    from rtlabel.server import app
    c = TestClient(app)
    assert c.get("/api/version").json()["version"] == __version__
    page = c.get("/")
    assert f"v{__version__}" in page.text and "{{VERSION}}" not in page.text
    assert "no-store" in page.headers["cache-control"]
    assert "no-store" in c.get(f"/static/app.js?v={__version__}").headers["cache-control"]
    assert len(c.get("/api/symbols").json()["symbols"]) == len(__import__("rtlabel.symbols").symbols.SYMBOLS)


# --- lists of labels ------------------------------------------------------------------

def test_split_entries():
    from rtlabel.bulk import split_entries
    assert split_entries("foo\n\nbar\nbaz\n", 2) == ["foo\n", "bar\nbaz"]
    assert split_entries("A\nB\nC\n\nD\nE\n\n", 2) == ["A\nB", "C\n", "D\nE"]
    assert split_entries("A\nB\nC", 1) == ["A", "B", "C"]
    assert split_entries("A\nB\n\n\nC\n", 2, "blank") == ["A\nB", "C"]
    assert split_entries("  \n", 2) == []


def test_render_list_uniform_size_and_length():
    from rtlabel.bulk import apply_entry, render_list
    spec = {"tape_mm": 12, "border": True,
            "elements": [{"type": "text", "text": "x", "font": "labelmaker", "bold": True}, {"type": "space", "mm": 2}]}
    assert apply_entry(spec, "HI")["elements"][0]["text"] == "HI"
    assert spec["elements"][0]["text"] == "x"          # template untouched
    rs = render_list(spec, ["KITCHEN\nLIGHTS", "BATH jg\nFAN", "A"])
    assert len({r.length_mm for r in rs}) == 1
    assert len({r.text_sizes[0] for r in rs}) == 1
    rs = render_list(spec, ["KITCHEN LIGHTS LONG", "A"], same_length=False)
    assert rs[0].length_mm > rs[1].length_mm


def test_tape_layout_list():
    lay = layout([40, 50, 60], copies=2, margin="medium", cutting=True)
    labels = [s for s in lay.segments if s.kind == "label"]
    assert [s.item for s in labels] == [0, 0, 1, 1, 2, 2]
    assert [s.n for s in labels] == [1, 2, 3, 4, 5, 6]
    assert lay.labels == 6 and lay.designs == 3
    assert [c.how for c in lay.cuts] == ["pause", "end"] * 6
    assert lay.total_mm == 6 * 24 + 2 * (40 + 50 + 60)
    off = layout([40, 50], margin="medium", cutting=False)
    assert off.waste_mm == 48 and not off.confirmed


def test_printed_view_matches_raster():
    from rtlabel.render import render_label
    r = render_label({"tape_mm": 12, "elements": [{"type": "text", "text": "VAV", "font": "labelmaker"}]})
    pv = r.printed
    assert pv.size == r.design.size and set(pv.tobytes()) <= {0, 255}
    # same black dots as the bitmap that is sent (rotated back to label orientation)
    back = r.raster.rotate(90, expand=True).convert("L")
    off = (back.height - pv.height) // 2
    assert back.crop((0, off, pv.width, off + pv.height)).tobytes() == pv.tobytes()


def test_list_print_with_mock(tmp_path):
    from rtlabel.bulk import render_list
    from rtlabel.mock import MockPrinter
    from rtlabel.printer import Printer
    from rtlabel.transport import TcpTransport

    async def run():
        mock = MockPrinter(out_dir=tmp_path)
        server = await mock.serve("127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        p = Printer(TcpTransport("127.0.0.1", port))
        await p.connect(timeout=3)
        rs = render_list({"tape_mm": 12, "elements": [{"type": "text", "font": "labelmaker"}]}, ["A", "B", "C"])
        seen = []
        res = await p.print_rasters([(r.raster_bytes(), r.width, r.height) for r in rs], copies=1,
                                    progress=lambda n, t, i: seen.append((n, t, i)),
                                    stop=lambda: len(seen) >= 2)
        await p.disconnect()
        server.close()
        return res, seen

    res, seen = asyncio.run(run())
    assert seen == [(1, 3, 0), (2, 3, 1)]
    assert res["labels"] == 2 and res["stopped"]


def test_scan_tells_classic_from_le(monkeypatch):
    from rtlabel import transport as T
    outputs = {
        ("devices",): "Device 05:03:00:0E:A9:3A TH110-A93A\nDevice 85:03:00:0E:A9:3A TH110-A93A\n"
                      "Device 85:03:00:0E:A9:3B TH110-A93B-BLE\n",
        ("info", "85:03:00:0E:A9:3B"): "\tPaired: no\n\tAddressType: public\n",
        ("info", "05:03:00:0E:A9:3A"): "\tPaired: yes\n\tAddressType: public\n"
                                       "\tUUID: Serial Port               (00001101-0000-1000-8000-00805f9b34fb)\n",
        ("info", "85:03:00:0E:A9:3A"): "\tPaired: no\n\tAddressType: public\n"
                                       "\tUUID: Unknown                   (0000ff00-0000-1000-8000-00805f9b34fb)\n",
    }

    async def fake(*args):
        return outputs[args]
    monkeypatch.setattr(T, "_bluetoothctl", fake)

    async def no_discover(_s):
        return None
    monkeypatch.setattr(T, "_bluetoothctl_discover", no_discover)
    import builtins
    real_import = builtins.__import__
    monkeypatch.setattr(builtins, "__import__",
                        lambda n, *a, **k: (_ for _ in ()).throw(ImportError()) if n == "bleak" else real_import(n, *a, **k))
    devs = {d["address"]: d for d in asyncio.run(T.scan(0.1))}
    assert devs["05:03:00:0E:A9:3A"]["transport"] == "rfcomm" and devs["05:03:00:0E:A9:3A"]["paired"]
    assert devs["85:03:00:0E:A9:3A"]["transport"] == "ble" and not devs["85:03:00:0E:A9:3A"]["paired"]
    assert devs["85:03:00:0E:A9:3B"]["transport"] == "ble"          # by its "-BLE" name alone


def test_list_waits_for_cut(tmp_path):
    """With cutting on the printer stays busy (05 20 = 2) until you cut; the next label must wait."""
    from rtlabel.bulk import render_list

    async def run():
        mock = MockPrinter(out_dir=tmp_path)
        mock.cutting, mock.cut_seconds = 1, 1.2
        server = await mock.serve("127.0.0.1", 0)
        p = Printer(TcpTransport("127.0.0.1", server.sockets[0].getsockname()[1]))
        p.ready_poll = 0.1
        await p.connect(timeout=3)
        rs = render_list({"tape_mm": 12, "elements": [{"type": "text", "font": "labelmaker"}]}, ["A", "B", "C"])
        waits = []
        res = await p.print_rasters([(r.raster_bytes(), r.width, r.height) for r in rs], waiting=waits.append)
        await p.disconnect()
        server.close()
        return mock, res, waits

    mock, res, waits = asyncio.run(run())
    assert res["labels"] == 3 and len(mock.prints) == 3
    assert mock.jams == 0
    assert waits.count(True) == 2 and waits.count(False) == 2


def test_empty_line_keeps_its_place():
    """'FOO\n' puts FOO on the top line of a two-line label, not centred."""
    from rtlabel.render import render_label
    spec = {"tape_mm": 12, "elements": [{"type": "text", "font": "labelmaker", "bold": True}]}

    def ink_rows(text):
        d = render_label({**spec, "elements": [{**spec["elements"][0], "text": text}]}).printed
        rows = [y for y in range(d.height) if min(d.crop((0, y, d.width, y + 1)).tobytes()) == 0]
        return rows[0], rows[-1]

    top2, bottom2 = ink_rows("FOO\nBAR")
    top1, bottom1 = ink_rows("FOO\n")
    low_t, low_b = ink_rows("\nBAR")
    assert abs(top1 - top2) <= 1 and bottom1 < (top2 + bottom2) / 2     # FOO on the first line
    assert abs(low_b - bottom2) <= 1 and low_t > (top2 + bottom2) / 2   # BAR on the second line


def test_joined_strip_layout_and_raster():
    from rtlabel.bulk import join_rasters, render_list
    t = layout([40, 50], copies=2, margin="medium", cutting=True, joined=True)
    assert t.waste_mm == FEED_MM and t.total_mm == FEED_MM + 180
    assert [c.how for c in t.cuts] == ["pause", "end", "trim", "trim", "trim"]
    off = layout([40, 50], margin="medium", cutting=False, joined=True)
    assert [s.mark for s in off.segments if s.kind == "label"] == [True, False]
    rs = render_list({"tape_mm": 12, "elements": [{"type": "text", "font": "labelmaker"}]}, ["A", "B"])
    data, w, h = join_rasters(rs, copies=2)
    assert w == rs[0].width and h == 2 * (rs[0].height + rs[1].height) and len(data) == w // 8 * h
