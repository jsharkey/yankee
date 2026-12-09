"""What physically comes out of a TH110: feed waste, cut marks, copies and cut points.

Based on the TH110 user manual (sections 6.5 Setting Margins, 6.8 Cutting, 6.10 Printing)
and a measured test print:

* The cutter sits 24 mm ahead of the print head ("FEED distance"). A test print showed
  24.2 mm of blank tape before the printed cut mark.
* *Label margin* (set on the printer only: Wide / Medium / Narrow / Chain; default Medium).
* *Cutting* (05 24 / 05 25, synced with the app; default OFF).
* Cutting OFF with Medium/Narrow: the printer prints a cut mark (":") where the label starts
  and feeds the label end to the cutter. The 24 mm before the mark is waste. In the test
  print the mark sat on the first row of the image sent.
* Cutting ON with Medium/Narrow: the printer stops after the 24 mm feed and asks you to cut,
  then again after every copy. No cut mark, and the feed waste happens only once.
* Chain: labels are printed back to back with no feed between them. After "Feed OK?" the
  tape is fed and you cut off the whole strip. Cutting must be OFF ("Invalid" otherwise).
* Wide: 24 mm of blank tape on each side. With app jobs the leading 24 mm presumably stays
  on the label, because no cut mark is printed. This mode is unconfirmed.

App jobs use the image length as the label length; the printer's own 5 mm / 3 mm margins
apply to text typed on the printer. Each copy is sent as a separate job, like the app does.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

FEED_MM = 24.0
MARGINS = ("wide", "medium", "narrow", "chain")


@dataclass
class Segment:
    kind: str                 # "waste" | "lead" | "label"
    mm: float
    copy: Optional[int] = None
    mark: bool = False        # printer prints its ":" cut mark at the start of this segment
    note: str = ""


@dataclass
class Cut:
    at_mm: float              # distance from the start of the strip
    how: str                  # lever cuts: "end" (after the feed) | "pause" (printer stops and asks)
                              # scissors: "mark" (at the printed dots) | "trim" (required, nothing
                              # printed) | "guide" (optional, nothing printed)
    note: str = ""
    copy: Optional[int] = None


@dataclass
class TapeLayout:
    margin: str
    cutting: bool
    copies: int
    label_mm: float
    segments: list[Segment] = field(default_factory=list)
    cuts: list[Cut] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    confirmed: bool = False

    @property
    def total_mm(self) -> float:
        return round(sum(s.mm for s in self.segments), 1)

    @property
    def waste_mm(self) -> float:
        return round(sum(s.mm for s in self.segments if s.kind == "waste"), 1)

    cut_chain: bool = True

    @property
    def pieces(self) -> int:
        """Labels you end up holding (waste pieces not counted)."""
        return 1 if self.margin == "chain" and not self.cut_chain else self.copies

    def to_dict(self) -> dict:
        d = asdict(self)          # cuts stay in the order you make them
        d.update(total_mm=self.total_mm, waste_mm=self.waste_mm, cut_count=len(self.cuts),
                 pieces=self.pieces, feed_mm=FEED_MM)
        return d


def layout(label_mm: float, copies: int = 1, margin: str = "medium", cutting: bool = False,
           cut_chain: bool = True) -> TapeLayout:
    """Predict the tape for ``copies`` app jobs of ``label_mm`` each."""
    margin = (margin or "medium").lower()
    if margin not in MARGINS:
        raise ValueError(f"margin must be one of {', '.join(MARGINS)}")
    copies = max(1, int(copies))
    L = round(float(label_mm), 1)
    t = TapeLayout(margin, bool(cutting), copies, L, cut_chain=cut_chain)
    pos = 0.0

    def add(seg: Segment) -> None:
        nonlocal pos
        t.segments.append(seg)
        pos = round(pos + seg.mm, 1)

    if margin == "chain":
        if cutting:
            t.warnings.append('Cutting is on, which the printer does not allow with Chain margins '
                              '(it shows "Invalid"). Turn cutting off or change the label margin.')
        add(Segment("waste", FEED_MM, note="feed distance; cut it off"))
        start = pos
        bounds = []
        for i in range(copies):
            add(Segment("label", L, copy=i + 1))
            if i + 1 < copies:
                bounds.append(pos)
        t.cuts.append(Cut(pos, "end", 'after "Feed OK?", push the cutter lever'))
        t.cuts.append(Cut(start, "trim", "cut off the feed tape"))
        if cut_chain:
            t.cuts += [Cut(b, "guide", "cut here if you want separate labels") for b in bounds]
        return t

    if margin == "wide":
        for i in range(copies):
            add(Segment("lead", FEED_MM, copy=i + 1, note="24 mm margin, part of the label"))
            add(Segment("label", L, copy=i + 1))
            t.cuts.append(Cut(pos, "end", "cut at the cutter after the feed", copy=i + 1))
        if cutting:
            t.warnings.append("The manual describes Cutting for Medium and Narrow margins only; "
                              "with Wide margins this preview assumes it changes nothing.")
        return t

    # medium / narrow
    if cutting:
        add(Segment("waste", FEED_MM, note="feed distance"))
        t.cuts.append(Cut(pos, "pause", "printer stops: cut, then press Enter"))
        for i in range(copies):
            add(Segment("label", L, copy=i + 1))
            last = i + 1 == copies
            t.cuts.append(Cut(pos, "end" if last else "pause",
                              "cut at the cutter after the feed" if last else
                              "printer stops after this copy: cut, then press Enter", copy=i + 1))
    else:
        for i in range(copies):
            add(Segment("waste", FEED_MM, note="feed distance; cut it off"))
            add(Segment("label", L, copy=i + 1, mark=True))
            t.cuts.append(Cut(pos, "end", "cut at the cutter after the feed", copy=i + 1))
            t.cuts.append(Cut(round(pos - L, 1), "mark", "trim the feed tape off at the printed dots", copy=i + 1))
        t.confirmed = copies == 1   # matches the measured single-copy test print
    return t
