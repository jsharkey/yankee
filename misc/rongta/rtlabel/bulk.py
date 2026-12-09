"""Lists of labels: turn a block of text into one label per entry.

A list is printed with the current design as the template: each entry replaces the text of
the design's first text element, and everything else (font, size, border, length, other
elements) stays the same. Each entry is a separate print job, like a copy, so with the
printer's Cutting setting on it stops between labels for you to push the cutter lever.
"""

from __future__ import annotations

import copy
from typing import Any

from .render import Rendered, render_label

MAX_LABELS = 200
SPLITS = ("lines", "blank")


def split_entries(text: str, lines_per_label: int = 2, split: str = "lines") -> list[str]:
    """Split ``text`` into label texts.

    ``split="lines"``: every ``lines_per_label`` lines make one label. An empty line is a
    line too (it stays empty on the label); only trailing newlines at the end are dropped. ``split="blank"``: labels are separated by blank lines, and each keeps its
    own line breaks."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if split not in SPLITS:
        raise ValueError(f"split must be one of {', '.join(SPLITS)}")
    if split == "blank":
        blocks, cur = [], []
        for ln in text.split("\n"):
            if ln.strip():
                cur.append(ln.rstrip())
            elif cur:
                blocks.append("\n".join(cur)); cur = []
        if cur:
            blocks.append("\n".join(cur))
        return blocks
    n = max(1, int(lines_per_label or 1))
    text = text.rstrip("\n")
    if not text.strip():
        return []
    lines = [ln.rstrip() for ln in text.split("\n")]       # empty lines are kept as empty lines
    return ["\n".join(lines[i:i + n]) for i in range(0, len(lines), n)]


def apply_entry(spec: dict[str, Any], text: str) -> dict[str, Any]:
    """A copy of ``spec`` whose first text element shows ``text`` (one is added if needed)."""
    out = copy.deepcopy(spec)
    els = out.setdefault("elements", [])
    for el in els:
        if el.get("type") == "text":
            el["text"] = text
            break
    else:
        els.insert(0, {"type": "text", "text": text, "font": "labelmaker", "bold": True})
    return out


def render_list(spec: dict[str, Any], entries: list[str], head_dots: int = 96,
                same_length: bool = True) -> list[Rendered]:
    """Render one label per entry. With ``same_length`` (and no fixed length in the design),
    every label gets the length of the longest one, so a row of labels lines up."""
    if not entries:
        raise ValueError("the list is empty")
    if len(entries) > MAX_LABELS:
        raise ValueError(f"the list has {len(entries)} labels; the limit is {MAX_LABELS} per job")
    out = [render_label(apply_entry(spec, e), head_dots) for e in entries]
    # one text size for the whole list: the smallest that auto-fit chose for any entry
    first = next((el for el in spec.get("elements", []) if el.get("type") == "text"), None)
    sizes = [r.text_sizes[0] for r in out if r.text_sizes]
    if first is not None and not int(first.get("size") or 0) and len(set(sizes)) > 1:
        spec = copy.deepcopy(spec)
        next(el for el in spec["elements"] if el.get("type") == "text")["size"] = min(sizes)
        out = [render_label(apply_entry(spec, e), head_dots) for e in entries]
    if same_length and not float(spec.get("length_mm") or 0) and len(out) > 1:
        longest = max(r.length_mm for r in out)
        if any(abs(r.length_mm - longest) > 0.01 for r in out):
            fixed = dict(spec, length_mm=longest)
            out = [render_label(apply_entry(fixed, e), head_dots) for e in entries]
    return out


def join_rasters(renders: list[Rendered], copies: int = 1) -> tuple[bytes, int, int]:
    """All labels (``copies`` of each, in order) as one raster job: one strip, one feed."""
    order = [r for r in renders for _ in range(max(1, copies))]
    width = order[0].width
    if any(r.width != width for r in order):
        raise ValueError("labels have different widths")
    return b"".join(r.raster_bytes() for r in order), width, sum(r.height for r in order)
