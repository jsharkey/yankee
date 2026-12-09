"""Inline symbols for label text: write ``{duplex}`` in a text field to get the symbol.

Each symbol is drawn from a few primitives in a unit box (height 1.0, given width), so the
same definition renders crisply on the 203 dpi printer and as an SVG button in the web UI.
Shapes follow common US residential plan legends (ANSI Y32.9 / NECA 100). A duplex receptacle is
a circle with two parallel vertical lines that start at the top of the circle and run past its
bottom toward the wall. A single receptacle has one line and a quad is a grid. A GFCI is a duplex
with "GFI" beside it. A ceiling light is a circle with four short ticks, a ceiling fan is four
blades round a hub, and a special-purpose outlet is a circle with a triangle.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

TOKEN = re.compile(r"\{([a-z0-9_]+)\}")

# primitives (unit box coordinates, y down):
#   ("circle", cx, cy, r, filled)          ("line", x1, y1, x2, y2)
#   ("rect", x0, y0, x1, y1, filled)       ("poly", [(x, y), ...], filled)
#   ("halfdisc", cx, cy, r)  left half filled      ("text", x, y_baseline, size, "ABC")


@dataclass(frozen=True)
class Symbol:
    id: str
    label: str
    group: str
    width: float
    parts: tuple
    scale: float = 1.3            # symbol height relative to the cap height of the text
    stroke: float = 1.0           # stroke multiplier


def _receptacle(n: int, w: float = 1.0, cx: Optional[float] = None, r: float = 0.37) -> tuple:
    """Plan-style receptacle: circle out in the room, ``n`` vertical lines starting at the top of the
    circle and running past its bottom to the wall (wall below)."""
    cx = w / 2 if cx is None else cx
    cy = 0.04 + r
    spread = {1: [0.0], 2: [-0.135, 0.135], 3: [-0.2, 0, 0.2]}[n]
    return (("circle", cx, cy, r, False),) + tuple(("line", cx + d, cy - r, cx + d, 0.98) for d in spread)


def _ring_letter(letter: str, size: float = 0.48) -> tuple:
    return (("circle", 0.5, 0.5, 0.42, False), ("text", 0.5, 0.5, size, letter))


def _blade(cx: float, cy: float, angle: float, length: float = 0.36, width: float = 0.17) -> tuple:
    """A fan blade: an ellipse from the hub outwards, as a filled polygon."""
    pts = []
    for k in range(16):
        t = 2 * math.pi * k / 16
        ex, ey = length / 2 * math.cos(t), width / 2 * math.sin(t)
        d = 0.08 + length / 2                     # blade centre distance from hub centre
        x = cx + (ex + d) * math.cos(angle) - ey * math.sin(angle)
        y = cy + (ex + d) * math.sin(angle) + ey * math.cos(angle)
        pts.append((round(x, 3), round(y, 3)))
    return ("poly", pts, True)


DUPLEX = _receptacle(2)
TICK = 0.14   # ceiling-light tick length

SYMBOLS: dict[str, Symbol] = {s.id: s for s in (
    # receptacles (vertical lines toward the wall, as drawn in plan legends)
    Symbol("duplex", "Duplex receptacle", "Receptacles", 1.0, DUPLEX, 1.38),
    Symbol("single", "Single receptacle", "Receptacles", 1.0, _receptacle(1), 1.38),
    Symbol("triplex", "Triplex receptacle", "Receptacles", 1.0, _receptacle(3), 1.38),
    Symbol("quad", "Quad (fourplex) receptacle", "Receptacles", 1.0,
           DUPLEX + (("line", 0.02, 0.27, 0.98, 0.27), ("line", 0.02, 0.55, 0.98, 0.55)), 1.38),
    Symbol("gfci", "GFCI duplex", "Receptacles", 2.2, DUPLEX + (("text", 1.04, 0.74, 0.44, "GFI"),), 1.38),
    Symbol("wp", "Weatherproof duplex", "Receptacles", 2.0, DUPLEX + (("text", 1.04, 0.74, 0.44, "WP"),), 1.38),
    Symbol("switched", "Half-switched duplex", "Receptacles", 1.0,
           (("halfdisc", 0.5, 0.41, 0.37),) + DUPLEX, 1.38),
    Symbol("special", "Special purpose / 240 V outlet", "Receptacles", 1.0,
           (("circle", 0.5, 0.5, 0.42, False), ("poly", [(0.5, 0.22), (0.76, 0.68), (0.24, 0.68)], True))),
    Symbol("floor", "Floor duplex receptacle", "Receptacles", 1.0,
           (("rect", 0.04, 0.04, 0.96, 0.96, False), ("circle", 0.5, 0.42, 0.24, False),
            ("line", 0.42, 0.18, 0.42, 0.84), ("line", 0.58, 0.18, 0.58, 0.84)), 1.4),
    # switches (S with a subscript, as drawn on plans)
    Symbol("sw", "Switch", "Switches", 0.75, (("text", 0.36, 0.5, 0.85, "S"),)),
    Symbol("sw3", "3-way switch", "Switches", 1.15,
           (("text", 0.36, 0.5, 0.85, "S"), ("text", 0.88, 0.78, 0.48, "3"))),
    Symbol("sw4", "4-way switch", "Switches", 1.15,
           (("text", 0.36, 0.5, 0.85, "S"), ("text", 0.88, 0.78, 0.48, "4"))),
    Symbol("dimmer", "Dimmer switch", "Switches", 1.2,
           (("text", 0.36, 0.5, 0.85, "S"), ("text", 0.9, 0.78, 0.48, "D"))),
    # lighting and devices
    Symbol("light", "Ceiling light", "Lighting", 1.0,
           (("circle", 0.5, 0.5, 0.3, False),
            ("line", 0.5, 0.2 - TICK, 0.5, 0.2), ("line", 0.5, 0.8, 0.5, 0.8 + TICK),
            ("line", 0.2 - TICK, 0.5, 0.2, 0.5), ("line", 0.8, 0.5, 0.8 + TICK, 0.5)), 1.4),
    Symbol("lightx", "Light fixture (circle with X)", "Lighting", 1.0,
           (("circle", 0.5, 0.5, 0.42, False), ("line", 0.2, 0.2, 0.8, 0.8), ("line", 0.8, 0.2, 0.2, 0.8))),
    Symbol("outlet", "Ceiling outlet (plain)", "Lighting", 1.0, (("circle", 0.5, 0.5, 0.42, False),)),
    Symbol("recessed", "Recessed light", "Lighting", 1.0, _ring_letter("R")),
    Symbol("walllight", "Wall light", "Lighting", 1.15,
           (("line", 0.06, 0.1, 0.06, 0.9), ("line", 0.06, 0.5, 0.3, 0.5), ("circle", 0.69, 0.5, 0.38, False))),
    Symbol("fan", "Ceiling fan", "Lighting", 1.0,
           (("circle", 0.5, 0.5, 0.1, True),) + tuple(_blade(0.5, 0.5, math.radians(a)) for a in (45, 135, 225, 315)),
           1.5),
    Symbol("jbox", "Junction box", "Lighting", 1.0, _ring_letter("J")),
    Symbol("smoke", "Smoke detector", "Lighting", 1.0, _ring_letter("SD", 0.36)),
    Symbol("fluor", "Fluorescent / LED strip", "Lighting", 2.2,
           (("rect", 0.04, 0.3, 2.16, 0.7, False), ("line", 0.04, 0.5, 2.16, 0.5))),
    # general
    Symbol("bolt", "High voltage", "Other", 0.75,
           (("poly", [(0.48, 0.0), (0.08, 0.56), (0.36, 0.56), (0.22, 1.0), (0.68, 0.4), (0.4, 0.4), (0.6, 0.0)], True),)),
    Symbol("ground", "Ground", "Other", 1.0,
           (("line", 0.5, 0.0, 0.5, 0.42), ("line", 0.08, 0.42, 0.92, 0.42), ("line", 0.24, 0.66, 0.76, 0.66),
            ("line", 0.4, 0.9, 0.6, 0.9))),
    Symbol("check", "Check mark", "Other", 0.95,
           (("poly", [(0.04, 0.55), (0.18, 0.42), (0.36, 0.62), (0.8, 0.08), (0.92, 0.2), (0.36, 0.9)], True),)),
)}

#: Characters the bundled font already has; the UI inserts these as plain text.
CHARACTERS = [
    ("→", "Arrow right"), ("←", "Arrow left"), ("↑", "Arrow up"), ("↓", "Arrow down"), ("↔", "Arrow both ways"),
    ("°", "Degree"), ("Ω", "Ohm"), ("±", "Plus-minus"), ("µ", "Micro"), ("Φ", "Phase"), ("∆", "Delta"),
    ("≤", "Less or equal"), ("≥", "Greater or equal"), ("½", "Half"), ("¼", "Quarter"), ("¾", "Three quarters"),
    ("²", "Squared"), ("•", "Bullet"),
]


def split_runs(line: str) -> list:
    """Split a line into str runs and Symbol objects. Unknown {tokens} stay as text."""
    out, pos = [], 0
    for m in TOKEN.finditer(line):
        sym = SYMBOLS.get(m.group(1))
        if sym is None:
            continue
        if m.start() > pos:
            out.append(line[pos:m.start()])
        out.append(sym)
        pos = m.end()
    if pos < len(line):
        out.append(line[pos:])
    return out


def _font(size: int) -> ImageFont.FreeTypeFont:
    from .render import load_font
    return load_font("labelmaker", max(4, size), True)


def render_symbol(sym: Symbol, height: int, stroke_ratio: float = 0.1) -> Image.Image:
    """Draw a symbol ``height`` px tall (supersampled 4x, returned as "L", white background)."""
    k = 4
    H = max(4, height) * k
    W = max(1, round(sym.width * H))
    mult = sym.stroke if sym.stroke != 1.0 else (0.65 if sym.group == "Receptacles" else 1.0)
    sw = max(k, round(H * stroke_ratio * mult))
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    P = lambda x, y: (x * H, y * H)
    for part in sym.parts:
        kind = part[0]
        if kind == "circle":
            _, cx, cy, r, filled = part
            box = [cx * H - r * H, cy * H - r * H, cx * H + r * H, cy * H + r * H]
            d.ellipse(box, fill=0 if filled else None, outline=0, width=sw)
        elif kind == "halfdisc":
            _, cx, cy, r = part
            d.pieslice([cx * H - r * H, cy * H - r * H, cx * H + r * H, cy * H + r * H], 90, 270, fill=0)
        elif kind == "line":
            _, x1, y1, x2, y2 = part
            d.line([P(x1, y1), P(x2, y2)], fill=0, width=sw)
        elif kind == "rect":
            _, x0, y0, x1, y1, filled = part
            d.rectangle([*P(x0, y0), *P(x1, y1)], fill=0 if filled else None, outline=0, width=sw)
        elif kind == "poly":
            _, pts, filled = part
            d.polygon([P(x, y) for x, y in pts], fill=0 if filled else None, outline=0)
        elif kind == "text":
            _, x, y, size, txt = part
            f = _font(round(size * H))
            # x is the left edge for text placed beside a symbol (x > 1), else the centre
            anchor = "lm" if x >= 1.0 and len(txt) > 1 else "mm"
            d.text(P(x, y), txt, font=f, fill=0, anchor=anchor)
    return im.resize((max(1, W // k), H // k), Image.LANCZOS)


def advance(sym: Symbol, height: int) -> int:
    return max(1, round(sym.width * height))


def to_svg(sym: Symbol, px: int = 28) -> str:
    """Inline SVG for the UI button (currentColor strokes)."""
    sw = 0.1
    els = []
    for part in sym.parts:
        kind = part[0]
        if kind == "circle":
            _, cx, cy, r, filled = part
            els.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{"currentColor" if filled else "none"}" '
                       f'stroke="currentColor" stroke-width="{sw}"/>')
        elif kind == "halfdisc":
            _, cx, cy, r = part
            els.append(f'<path d="M{cx},{cy - r} A{r},{r} 0 0 0 {cx},{cy + r} Z" fill="currentColor"/>')
        elif kind == "line":
            _, x1, y1, x2, y2 = part
            els.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="currentColor" stroke-width="{sw}"/>')
        elif kind == "rect":
            _, x0, y0, x1, y1, filled = part
            els.append(f'<rect x="{x0}" y="{y0}" width="{x1 - x0:.3f}" height="{y1 - y0:.3f}" '
                       f'fill="{"currentColor" if filled else "none"}" stroke="currentColor" stroke-width="{sw}"/>')
        elif kind == "poly":
            _, pts, filled = part
            pp = " ".join(f"{x},{y}" for x, y in pts)
            els.append(f'<polygon points="{pp}" fill="{"currentColor" if filled else "none"}"/>')
        elif kind == "text":
            _, x, y, size, txt = part
            anchor = "start" if x >= 1.0 and len(txt) > 1 else "middle"
            els.append(f'<text x="{x}" y="{y}" font-size="{size}" font-weight="700" font-family="Arial, Liberation Sans, sans-serif" '
                       f'text-anchor="{anchor}" dominant-baseline="central" fill="currentColor">{txt}</text>')
    w = round(sym.width * px)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {sym.width} 1" width="{w}" height="{px}" '
            f'aria-hidden="true">{"".join(els)}</svg>')


def catalog() -> dict:
    return {
        "symbols": [{"id": s.id, "label": s.label, "group": s.group, "token": "{" + s.id + "}", "svg": to_svg(s)}
                    for s in SYMBOLS.values()],
        "characters": [{"char": c, "label": n} for c, n in CHARACTERS],
    }
