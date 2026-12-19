"""Command line: ``rtlabel serve | scan | info | settings | test | print | mock`` (``tm95`` is an alias)."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

TEST_LABEL = {
    "tape_mm": 12, "length_mm": 60, "border": True, "halign": "left",
    "elements": [{"type": "text", "text": "START  FR 123", "font": "sans", "bold": True}],
}


def _target_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("-t", "--transport", default="rfcomm", choices=["rfcomm", "serial", "ble", "tcp"])
    p.add_argument("-a", "--address", help="MAC, serial port, BLE id or host:port (required unless --dry-run)")
    p.add_argument("-c", "--channel", type=int, default=1, help="RFCOMM channel (default 1)")
    p.add_argument("-m", "--model", choices=["auto", "TH110", "TM95", "TD210"], default="auto")
    p.add_argument("--log", type=Path, help="save the protocol log (JSON) to this file")
    p.add_argument("--max-frame", type=int, help="override the frame size the printer reports "
                   "(the TH110 reports 2050; 512 is known to work)")


def _render_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--tape", type=float, default=12, help="tape width in mm (default 12)")
    p.add_argument("--rotate", type=int, choices=[90, 270], default=90, help="feed direction")
    p.add_argument("--mirror", action="store_true")
    p.add_argument("--density", choices=["light", "normal", "dark"])
    p.add_argument("--save", type=Path, help="also save the bitmap sent to the printer as PNG")
    p.add_argument("--margin", choices=["wide", "medium", "narrow", "chain"], default="medium",
                   help="the printer's own Label margin setting, for the tape prediction (default medium)")


async def _connect(a):
    from .printer import Printer
    from .transport import make_transport
    if not a.address:
        sys.exit("give the printer's address with -a (see 'rtlabel scan')")
    p = Printer(make_transport(a.transport, a.address, a.channel),
                model=None if a.model == "auto" else a.model, max_frame=a.max_frame)
    await p.connect()
    return p


def _save_log(a, p) -> None:
    if p is not None and getattr(a, "log", None):
        a.log.write_text(json.dumps({"state": p.state(), "log": list(p.log)}, indent=2))
        print(f"protocol log saved to {a.log}")


async def _run_with_printer(a, body):
    p = None
    try:
        p = await _connect(a)
        return await body(p)
    finally:
        _save_log(a, p)
        if p is not None:
            await p.disconnect()


async def _print_spec(a, p, spec, copies=1, entries=None, join=False):
    """Render and print one label, or one per entry of a list (``entries``)."""
    from . import protocol as P
    from .bulk import render_list
    from .render import render_label
    spec = {**spec, "tape_mm": a.tape, "rotate": a.rotate, "mirror": a.mirror,
            "min_length_mm": p.model.min_length_mm if p else 30,
            "max_length_mm": p.model.max_length_mm if p else 300}
    head = p.head_dots if p else 96
    renders = render_list(spec, entries, head) if entries else [render_label(spec, head)]
    for w in dict.fromkeys(w for r in renders for w in r.warnings):
        print("warning:", w)
    if a.save:
        renders[0].raster.save(a.save)
        print(f"bitmap saved to {a.save}" + (" (first label)" if len(renders) > 1 else ""))
    from .tape import layout
    cutting = bool(p.info.get("cutting")) if p else bool(getattr(a, "cutting_on", False))
    t = layout([r.length_mm for r in renders], copies, a.margin, cutting, joined=join)
    what = (f"{t.designs} labels x {t.copies}" if t.designs > 1 else f"{t.copies} x {t.label_mm:.0f} mm label(s)")
    print(f"tape: {what}, margin {t.margin}, cutting {'on' if cutting else 'off'}: "
          f"{t.total_mm:.0f} mm of tape, {t.waste_mm:.0f} mm waste, {len(t.cuts)} cuts")
    for w in t.warnings:
        print("warning:", w)
    if p is None:
        for r, e in zip(renders, entries or [None]):
            label = f" {e!r}" if e is not None else ""
            print(f"rendered{label}: {r.width}x{r.height} dots, {r.length_mm:.1f} mm")
        return None

    def progress(n, total, i):
        if total > 1:
            print(f"label {n} of {total}" + (f": {entries[i]!r}" if entries else ""), flush=True)

    rasters = [(r.raster_bytes(), r.width, r.height) for r in renders]
    if join and entries:
        from .bulk import join_rasters
        rasters, copies = [join_rasters(renders, copies)], 1
    res = await p.print_rasters(rasters, copies,
                                P.DENSITY_PRESETS.get(a.density) if a.density else None,
                                timeout=600.0, progress=progress,
                                waiting=lambda on: on and print("waiting: push the cutter lever, then press Enter "
                                                                "on the printer", flush=True))
    print(json.dumps(res))
    return res


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="rtlabel",
                                 description="Rongta TH110 / TM95 / TD210 label printer tools")
    ap.add_argument("-v", "--verbose", action="store_true")
    from . import __version__
    ap.add_argument("-V", "--version", action="version",
                    version=f"rtlabel {__version__} ({Path(__file__).resolve().parent})")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the web UI")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8095)

    sub.add_parser("scan", help="list nearby / paired printers")

    i = sub.add_parser("info", help="connect, handshake and show what the printer reports")
    _target_args(i)

    st = sub.add_parser("settings", help="read the printer's print settings; optionally switch cutting")
    _target_args(st)
    st.add_argument("--cutting", choices=["on", "off"], help="the app's 'Enable Cutting' switch")

    t = sub.add_parser("test", help="connect, show info and print a 60 mm orientation test label")
    _target_args(t)
    _render_args(t)
    t.add_argument("--no-print", action="store_true", help="only connect and show info")

    pr = sub.add_parser("print", help="print a label")
    _target_args(pr)
    _render_args(pr)
    pr.add_argument("text", nargs="?", default="", help="label text (\\n for new lines)")
    pr.add_argument("--image", help="image file to print")
    pr.add_argument("--qr", help="QR code content")
    pr.add_argument("--barcode", help="Code 128 content")
    pr.add_argument("--length", type=float, default=0, help="label length in mm (0 = auto, min 30)")
    pr.add_argument("--copies", type=int, default=1)
    pr.add_argument("--border", action="store_true")
    pr.add_argument("--dry-run", action="store_true", help="render only, do not connect")
    pr.add_argument("--cutting-on", action="store_true", help="dry run only: predict with cutting on")
    pr.add_argument("--list", type=Path, metavar="FILE",
                    help="print a list of labels from a text file ('-' for stdin), styled like the text label")
    pr.add_argument("--lines", type=int, default=2, help="with --list: lines per label (default 2)")
    pr.add_argument("--split", choices=["lines", "blank"], default="lines",
                    help="with --list: every --lines lines (default), or at blank lines")
    pr.add_argument("--join", action="store_true",
                    help="with --list: send all labels as one strip (one 24 mm feed; cut apart with scissors)")
    pr.add_argument("--font", default="labelmaker", help="text font (default: labelmaker)")

    m = sub.add_parser("mock", help="run a fake printer on TCP")
    m.add_argument("--port", type=int, default=9100)
    m.add_argument("--out", default="mock-prints")
    m.add_argument("--max-frame", type=int, default=2050, help="pBuffLength to report (TH110: 2050)")
    m.add_argument("--model", default="TH110")
    m.add_argument("--cut-seconds", type=float, default=5.0,
                   help="with cutting on, stay busy this long after each label (you cutting)")

    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(levelname)s %(message)s")

    if a.cmd == "serve":
        from .server import run
        print(f"Label printer web UI on http://{a.host}:{a.port}/")
        run(a.host, a.port)
    elif a.cmd == "scan":
        from .transport import scan
        devices = asyncio.run(scan())
        if not devices:
            print("no devices found (pair the printer in your OS Bluetooth settings first)")
        for d in devices:
            mark = "*" if d.get("likely_printer") else " "
            print(f"{mark} {d['address']:20s} {d.get('transport', ''):7s} {d.get('name', '')}")
    elif a.cmd == "info":
        async def body(p):
            print(json.dumps(await p.refresh(), indent=2))
        asyncio.run(_run_with_printer(a, body))
    elif a.cmd == "settings":
        async def body(p):
            if a.cutting:
                res = await p.set_cutting(a.cutting == "on")
                if not res["accepted"]:
                    print("printer refused: check the printer's own 'Label margin' setting; "
                          "the official app says cutting does not work with 'Chain' margins")
                print("cutting:", res)
            print(json.dumps(await p.read_settings(), indent=2))
        asyncio.run(_run_with_printer(a, body))
    elif a.cmd == "test":
        async def body(p):
            state = await p.refresh()
            print(json.dumps(state, indent=2))
            print("settings:", json.dumps(await p.read_settings()))
            if not a.no_print:
                print("printing test label 'START  FR 123' with a border "
                      "(on a TH110 it should read normally, border evenly inside the tape)")
                await _print_spec(a, p, TEST_LABEL)
        asyncio.run(_run_with_printer(a, body))
    elif a.cmd == "print":
        els = []
        if a.image:
            els.append({"type": "image", "src": a.image})
        if a.qr:
            els.append({"type": "qr", "data": a.qr})
        entries = None
        if a.list:
            from .bulk import split_entries
            raw = sys.stdin.read() if str(a.list) == "-" else a.list.read_text(encoding="utf-8")
            entries = split_entries(raw, a.lines, a.split)
            if not entries:
                sys.exit("the list is empty")
        if a.text or entries:
            els.append({"type": "text", "text": a.text.replace("\\n", "\n"), "font": a.font, "bold": True})
        if a.barcode:
            els.append({"type": "barcode", "data": a.barcode})
        if not els:
            sys.exit("nothing to print: give text, --image, --qr or --barcode")
        spec = {"length_mm": a.length, "border": a.border, "elements": els}
        if a.dry_run:
            asyncio.run(_print_spec(a, None, spec, a.copies, entries, a.join))
        else:
            asyncio.run(_run_with_printer(a, lambda p: _print_spec(a, p, spec, a.copies, entries, a.join)))
    elif a.cmd == "mock":
        sys.argv = ["rtlabel-mock", "--port", str(a.port), "--out", a.out,
                    "--max-frame", str(a.max_frame), "--model", a.model, "--cut-seconds", str(a.cut_seconds)]
        from .mock import main as mock_main
        mock_main()


if __name__ == "__main__":
    main()
