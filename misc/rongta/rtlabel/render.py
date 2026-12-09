"""Label layout and rasterisation.

Geometry follows the official app's TM95 path (PrintEntryActivity.printOneCopy):

* 8 dots/mm (203 dpi);
* the design is landscape: ``length`` along the tape x ``tape width`` across it;
* printable band across the tape: 12 mm -> 10 mm, 9 -> 7.5, 6 -> 5, 3.5 -> 2;
* 1 mm unprintable at each end of the label length;
* the design is rotated 90 deg clockwise and centred on a raster that is
  ``head_dots`` wide (the printer's ``widthMaxDot``), one row per dot of length.
"""

from __future__ import annotations

import base64
import io
import os
import re
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

DOTS_PER_MM = 8
PRINTABLE_MM = {12.0: 10.0, 9.0: 7.5, 6.0: 5.0, 3.5: 2.0}
END_MARGIN_MM = 1.0


def printable_mm(tape_mm: float) -> float:
    return PRINTABLE_MM.get(float(tape_mm), max(1.0, float(tape_mm) - 2.0))


def mm(v: float) -> int:
    return max(0, int(round(float(v) * DOTS_PER_MM)))


# --- fonts -------------------------------------------------------------------------

BUNDLED_FONTS = os.path.join(os.path.dirname(__file__), "fonts")
FONT_DIRS = [
    BUNDLED_FONTS, "/usr/share/fonts", "/usr/local/share/fonts", os.path.expanduser("~/.fonts"),
    os.path.expanduser("~/.local/share/fonts"), "/Library/Fonts", "/System/Library/Fonts",
    os.path.expanduser("~/Library/Fonts"), os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts"),
]
PREFERRED = {
    "labelmaker": ["LiberationSans-Regular"],
    "labelmaker-bold": ["LiberationSans-Bold"],
    "sans": ["DejaVuSans", "LiberationSans-Regular", "Arial", "Helvetica", "NotoSans-Regular", "Roboto-Regular"],
    "sans-bold": ["DejaVuSans-Bold", "LiberationSans-Bold", "Arial Bold", "arialbd", "NotoSans-Bold", "Roboto-Bold"],
    "condensed": ["DejaVuSansCondensed", "LiberationSansNarrow-Regular", "ArialNarrow", "RobotoCondensed-Regular"],
    "condensed-bold": ["DejaVuSansCondensed-Bold", "LiberationSansNarrow-Bold", "ArialNarrow-Bold"],
    "serif": ["DejaVuSerif", "LiberationSerif-Regular", "Times New Roman", "times", "NotoSerif-Regular"],
    "serif-bold": ["DejaVuSerif-Bold", "LiberationSerif-Bold", "timesbd", "NotoSerif-Bold"],
    "mono": ["DejaVuSansMono", "LiberationMono-Regular", "Courier New", "cour", "NotoSansMono-Regular"],
    "mono-bold": ["DejaVuSansMono-Bold", "LiberationMono-Bold", "courbd"],
}


@lru_cache(maxsize=1)
def available_fonts() -> dict[str, str]:
    """stem -> path for every TrueType/OpenType font found on the system."""
    found: dict[str, str] = {}
    for d in FONT_DIRS:
        if not os.path.isdir(d):
            continue
        for root, _dirs, files in os.walk(d):
            for f in files:
                if f.lower().endswith((".ttf", ".otf", ".ttc")):
                    found.setdefault(Path(f).stem, os.path.join(root, f))
    return dict(sorted(found.items(), key=lambda kv: kv[0].lower()))


def font_choices() -> list[dict]:
    fonts = available_fonts()
    names = {"labelmaker": "Label maker (LW-300 style)", "sans": "Sans", "condensed": "Condensed",
             "serif": "Serif", "mono": "Mono"}
    out = [{"id": k, "label": v, "available": bool(resolve_font_path(k))} for k, v in names.items()]
    out += [{"id": stem, "label": stem, "available": True} for stem in fonts]
    return out


def resolve_font_path(name: str, bold: bool = False) -> Optional[str]:
    fonts = available_fonts()
    if name in PREFERRED:
        key = f"{name}-bold" if bold and f"{name}-bold" in PREFERRED else name
        for stem in PREFERRED[key]:
            if stem in fonts:
                return fonts[stem]
        return None
    return fonts.get(name) or (name if os.path.isfile(name) else None)


@lru_cache(maxsize=256)
def load_font(name: str, size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    path = resolve_font_path(name or "sans", bold)
    if path:
        return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


# --- elements ------------------------------------------------------------------------

#: "Label maker" look: an Arial-metric sans (bundled Liberation Sans, OFL) with open, fixed letter
#: spacing and tight cap-height line pitch, matched against Epson LW-300 two-line bold labels.
LABELMAKER_TRACKING = 0.11      # extra space between letters, as a fraction of the font size
DEFAULT_LINE_GAP = 0.45         # gap between lines, as a fraction of the cap height


def _tracking(el: dict, font_name: str, size: int) -> int:
    v = el.get("letter_spacing")
    if v not in (None, ""):
        return int(v)
    return max(1, round(size * LABELMAKER_TRACKING)) if font_name == "labelmaker" else 0


def _draw_block(text: str, font, tracking: int, gap: float, align: str, stroke: int = 0,
                bold: bool = False) -> Image.Image:
    """Lay out lines character by character (no kerning, like a label printer), with a line pitch
    based on the cap height; ``{token}`` symbols are drawn inline, centred on the capitals.
    Returns the block cropped to its ink."""
    from .symbols import Symbol, advance, render_symbol, split_runs
    lines = text.split("\n") if text else [""]
    size = font.size
    cap = max(1, -font.getbbox("H", anchor="ls")[1])
    pitch = max(1, round(cap * (1 + gap)))

    items_per_line = []
    for ln in lines:
        items = []
        for run in split_runs(ln):
            if isinstance(run, Symbol):
                items.append(run)
            else:
                items.extend(run)
        items_per_line.append(items)

    def adv(it) -> float:
        return advance(it, round(cap * it.scale)) if isinstance(it, Symbol) else font.getlength(it)

    widths = [sum(adv(it) for it in items) + tracking * max(0, len(items) - 1) for items in items_per_line]
    pad = size + stroke * 2
    W = int(max(widths) + 2 * pad) + 1
    H = int(cap + pitch * (len(lines) - 1) + 2 * pad) + 1
    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
    for i, (items, w) in enumerate(zip(items_per_line, widths)):
        x = pad + {"left": 0, "right": max(widths) - w}.get(align, (max(widths) - w) / 2)
        base = pad + cap + i * pitch
        for it in items:
            if isinstance(it, Symbol):
                h = round(cap * it.scale)
                sym = render_symbol(it, h, 0.12 if bold else 0.09)
                top = round(base - cap / 2 - h / 2)
                region = (round(x), top, round(x) + sym.width, top + sym.height)
                img.paste(ImageChops.darker(img.crop(region), sym), region[:2])
            else:
                d.text((x, base), it, font=font, fill=0, anchor="ls", stroke_width=stroke, stroke_fill=0)
            x += adv(it) + tracking
    # Crop to the ink sideways, but keep every line's place vertically (from the first line's cap
    # top to the last baseline), so an empty first or last line still takes up its line.
    top, bottom = pad, pad + cap + pitch * (len(lines) - 1)
    box = ImageOps.invert(img).getbbox()
    if not box:
        return Image.new("L", (1, bottom - top), 255)
    return img.crop((box[0], min(box[1], top), box[2], max(box[3], bottom)))


def render_text(el: dict, height: int, max_width: Optional[int]) -> Image.Image:
    text = str(el.get("text", "")).replace("\r\n", "\n")
    font_name = el.get("font") or "sans"
    labelmaker = font_name == "labelmaker"
    bold = bool(el.get("bold"))
    align = el.get("align") or ("left" if labelmaker else "center")
    gap = float(el.get("line_spacing", DEFAULT_LINE_GAP))
    # Auto size as if the text had at least this many lines, so one-line and two-line labels
    # share a text size (LW-300 behaviour). Default 2 for the label-maker preset, else 1.
    if "uniform" in el:
        fit_lines = 2 if el.get("uniform") else 1
    else:
        fit_lines = int(el.get("fit_lines") or (2 if labelmaker else 1))
    stroke = int(el.get("stroke", 0))
    size = int(el.get("size") or 0)

    def block(sz: int) -> Image.Image:
        return _draw_block(text, load_font(font_name, sz, bold), _tracking(el, font_name, sz), gap, align, stroke,
                           bold)

    if size <= 0:  # auto-fit: largest size whose block fits the band (and width if bounded)
        n_lines = len(text.split("\n"))
        probe = "\n".join(["H"] * fit_lines)
        lo, hi, best = 4, max(6, height * 2), 4
        while lo <= hi:
            mid = (lo + hi) // 2
            b = block(mid)
            hb = b.height
            if n_lines < fit_lines:
                hb = max(hb, _draw_block(probe, load_font(font_name, mid, bold), 0, gap, "left").height)
            if hb <= height and (max_width is None or b.width <= max_width):
                best, lo = mid, mid + 1
            else:
                hi = mid - 1
        size = best
    b = block(size)
    if b.height > height:            # fixed size too large: keep the middle of the block
        top = (b.height - height) // 2
        b = b.crop((0, top, b.width, top + height))
    img = Image.new("L", (b.width, height), 255)
    top = (height - b.height) // 2
    img.paste(b, (0, top))
    if el.get("underline"):
        y = min(height - 1, top + b.height + max(1, size // 12))
        ImageDraw.Draw(img).line([(0, y), (b.width, y)], fill=0, width=max(1, size // 14))
    img.info["font_size"] = size
    return img


def _decode_data_url(src: str) -> Image.Image:
    m = re.match(r"data:[^;,]*(;base64)?,(.*)", src, re.S)
    raw = base64.b64decode(m.group(2)) if m and m.group(1) else (m.group(2).encode() if m else base64.b64decode(src))
    return Image.open(io.BytesIO(raw))


def render_image(el: dict, height: int) -> Image.Image:
    src = el.get("src") or ""
    im = _decode_data_url(src) if not os.path.isfile(src) else Image.open(src)
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, im)
    im = im.convert("L")
    scale = float(el.get("scale", 1.0))
    h = max(1, int(height * scale))
    w = max(1, round(im.width * h / im.height))
    im = im.resize((w, h), Image.LANCZOS)
    if el.get("invert"):
        im = ImageOps.invert(im)
    out = Image.new("L", (w, height), 255)
    out.paste(im, (0, (height - h) // 2))
    return out


def render_qr(el: dict, height: int) -> Image.Image:
    try:
        import qrcode  # type: ignore
    except ImportError as e:
        raise ValueError("QR codes need the 'qrcode' package: pip install qrcode") from e
    q = qrcode.QRCode(border=0, error_correction={"L": 1, "M": 0, "Q": 3, "H": 2}[el.get("ecc", "M")])
    q.add_data(str(el.get("data", "")))
    q.make(fit=True)
    n = q.modules_count
    mod = max(1, height // n)          # integer module size keeps the code crisp
    img = Image.new("L", (n * mod, height), 255)
    off = (height - n * mod) // 2
    d = ImageDraw.Draw(img)
    for y, row in enumerate(q.modules):
        for x, v in enumerate(row):
            if v:
                d.rectangle([x * mod, off + y * mod, x * mod + mod - 1, off + y * mod + mod - 1], fill=0)
    return img


CODE128 = (
    "212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 112232 "
    "122132 122231 113222 123122 123221 223211 221132 221231 213212 223112 312131 311222 321122 "
    "321221 312212 322112 322211 212123 212321 232121 111323 131123 131321 112313 132113 132311 "
    "211313 231113 231311 112133 112331 132131 113123 113321 133121 313121 211331 231131 213113 "
    "213311 213131 311123 311321 331121 312113 312311 332111 314111 221411 431111 111224 111422 "
    "121124 121421 141122 141221 112214 112412 122114 122411 142112 142211 241211 221114 413111 "
    "241112 134111 111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 214121 "
    "412121 111143 111341 131141 114113 114311 411113 411311 113141 114131 311141 411131 211412 "
    "211214 211232 2331112"
).split()


def code128_values(data: str) -> list[int]:
    """Code 128 symbol values incl. start, checksum and stop (set B, set C for digit runs)."""
    if not data:
        raise ValueError("empty barcode")
    if any(not 32 <= ord(c) < 127 for c in data):
        raise ValueError("Code 128 (set B) supports printable ASCII only")
    vals: list[int] = []
    i, cur = 0, None
    while i < len(data):
        run = len(re.match(r"\d*", data[i:]).group(0))
        use_c = run >= 4 and (run % 2 == 0 or i + run == len(data) or run >= 6)
        if use_c:
            run -= run % 2
            if cur != "C":
                vals.append(105 if cur is None else 99)
                cur = "C"
            for j in range(i, i + run, 2):
                vals.append(int(data[j:j + 2]))
            i += run
        else:
            if cur != "B":
                vals.append(104 if cur is None else 100)
                cur = "B"
            vals.append(ord(data[i]) - 32)
            i += 1
    check = (vals[0] + sum(v * k for k, v in enumerate(vals[1:], 1))) % 103
    return vals + [check, 106]


def render_barcode(el: dict, height: int) -> Image.Image:
    data = str(el.get("data", ""))
    module = max(1, int(el.get("module", 2)))
    widths = "".join(CODE128[v] for v in code128_values(data))
    quiet = 10 * module
    total = quiet * 2 + sum(int(c) for c in widths) * module
    show_text = el.get("show_text", True) and height >= 40
    text_h = max(10, height // 4) if show_text else 0
    bar_h = height - text_h
    img = Image.new("L", (total, height), 255)
    d = ImageDraw.Draw(img)
    x, black = quiet, True
    for c in widths:
        w = int(c) * module
        if black:
            d.rectangle([x, 0, x + w - 1, bar_h - 1], fill=0)
        x += w
        black = not black
    if show_text:
        f = load_font(el.get("font") or "mono", text_h, False)
        tw = d.textlength(data, font=f)
        d.text(((total - tw) / 2, bar_h), data, font=f, fill=0)
    return img


RENDERERS = {"text": render_text, "image": render_image, "qr": render_qr, "barcode": render_barcode}


# --- layout --------------------------------------------------------------------------

@dataclass
class Rendered:
    design: Image.Image          # landscape, full tape width, "L"
    raster: Image.Image          # what is sent: head_dots wide, 1-bit, "1" (white=1)
    tape_px: int
    band: tuple[int, int]        # printable band (top, bottom) in design px
    length_mm: float
    warnings: list[str] = field(default_factory=list)
    spec: dict = field(default_factory=dict, repr=False)
    text_sizes: list[int] = field(default_factory=list)   # font size used by each text element

    def raster_bytes(self) -> bytes:
        """Rows of width/8 bytes, MSB first, 1 = black dot."""
        return ImageOps.invert(self.raster.convert("L")).convert("1", dither=Image.NONE).tobytes()

    @property
    def width(self) -> int:
        return self.raster.width

    @property
    def printed(self) -> Image.Image:
        """The design as it will print (black and white, same threshold as the raster), in
        label orientation. For previews: scale it smoothly, not pixel by pixel."""
        return printed_view(self.design, self.spec)

    @property
    def height(self) -> int:
        return self.raster.height


def png_b64(im: Image.Image) -> str:
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def render_label(spec: dict[str, Any], head_dots: int = 96) -> Rendered:
    tape_mm = float(spec.get("tape_mm", 12))
    tape_px = mm(tape_mm)
    band_h = mm(printable_mm(tape_mm))
    band_top = (tape_px - band_h) // 2
    gap = mm(spec.get("gap_mm", 2))
    pad = mm(spec.get("padding_mm", 2))
    fixed_len = float(spec.get("length_mm") or 0)
    warnings: list[str] = []

    elements = [e for e in spec.get("elements", []) if e.get("type") in RENDERERS or e.get("type") == "space"]
    end = mm(END_MARGIN_MM)
    bw = max(1, int(spec.get("border_px", 2))) if spec.get("border") else 0
    inset = bw + 2 if bw else 0
    full_band_h, band_top_full = band_h, band_top
    band_h, band_top = band_h - 2 * inset, band_top + inset
    pad += inset
    avail = (mm(fixed_len) - 2 * end - 2 * pad) if fixed_len else None
    parts: list[Image.Image] = []
    for el in elements:
        if el.get("type") == "space":
            parts.append(Image.new("L", (mm(el.get("mm", 3)), band_h), 255))
            continue
        try:
            if el["type"] == "text":
                n_text = sum(1 for e in elements if e.get("type") == "text")
                others = 0
                parts.append(render_text(el, band_h, None if avail is None else max(8, (avail - others) // max(1, n_text))))
            else:
                parts.append(RENDERERS[el["type"]](el, band_h))
        except ValueError as e:
            warnings.append(str(e))
        except Exception as e:  # bad image data etc.
            warnings.append(f"{el.get('type')}: {e}")

    content_w = sum(p.width for p in parts) + gap * max(0, len(parts) - 1)
    if fixed_len:
        length_px = mm(fixed_len)
        if fixed_len < float(spec.get("min_length_mm", 30)):
            warnings.append(f"the app never prints labels shorter than {float(spec.get('min_length_mm', 30)):.0f} mm "
                            "on this printer; the tape may not feed or cut correctly")
        if content_w > length_px - 2 * end:
            warnings.append(f"content ({content_w / DOTS_PER_MM:.1f} mm) is longer than the label")
    else:
        length_px = max(mm(spec.get("min_length_mm", 30)), content_w + 2 * pad + 2 * end)
    max_len = float(spec.get("max_length_mm", 300))
    if length_px > mm(max_len):
        warnings.append(f"label is {length_px / DOTS_PER_MM:.0f} mm; the app limits this printer to {max_len:.0f} mm")
    design = Image.new("L", (length_px, tape_px), 255)
    halign = spec.get("halign", "center")
    usable = length_px - 2 * end
    x = end + {"left": pad, "right": usable - content_w - pad}.get(halign, (usable - content_w) // 2)
    for p in parts:
        design.paste(p, (x, band_top))
        x += p.width + gap

    band_h, band_top = full_band_h, band_top_full
    if bw:
        ImageDraw.Draw(design).rectangle([end, band_top, length_px - end - 1, band_top + band_h - 1],
                                         outline=0, width=bw)
    if spec.get("invert"):
        band = design.crop((end, band_top, length_px - end, band_top + band_h))
        design.paste(ImageOps.invert(band), (end, band_top))
    # nothing may be printed outside the printable band / end margins
    mask = Image.new("L", design.size, 255)
    ImageDraw.Draw(mask).rectangle([end, band_top, length_px - end - 1, band_top + band_h - 1], fill=0)
    design.paste(255, mask=mask)

    raster = to_raster(design, head_dots, spec)
    text_sizes = [p.info["font_size"] for p in parts if "font_size" in p.info]
    return Rendered(design, raster, tape_px, (band_top, band_top + band_h), length_px / DOTS_PER_MM, warnings,
                    spec, text_sizes)


def _black_and_white(im: Image.Image, spec: dict) -> Image.Image:
    if spec.get("dither", "threshold") == "floyd":
        return im.convert("1")
    thr = int(spec.get("threshold", 160))
    return im.point(lambda v: 255 if v >= thr else 0).convert("1", dither=Image.NONE)


def printed_view(design: Image.Image, spec: Optional[dict] = None) -> Image.Image:
    return _black_and_white(design, spec or {}).convert("L")


def to_raster(design: Image.Image, head_dots: int, spec: Optional[dict] = None) -> Image.Image:
    spec = spec or {}
    rot = int(spec.get("rotate", 90)) % 360          # app: Matrix.postRotate(90) = clockwise
    im = design.rotate(-rot, expand=True) if rot else design.copy()
    if spec.get("mirror"):
        im = ImageOps.mirror(im)
    head = max(8, head_dots - head_dots % 8)
    canvas = Image.new("L", (head, im.height), 255)
    canvas.paste(im, ((head - im.width) // 2, 0))      # centred across the head, like the app
    return _black_and_white(canvas, spec)
