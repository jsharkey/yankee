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
from typing import Optional, Sequence, Union

FEED_MM = 24.0
MARGINS = ("wide", "medium", "narrow", "chain")


@dataclass
class Segment:
    kind: str                 # "waste" | "lead" | "label"
    mm: float
    copy: Optional[int] = None   # copy number of this label's design (1-based)
    mark: bool = False        # printer prints its ":" cut mark at the start of this segment
    note: str = ""
    item: Optional[int] = None   # which design (0-based index into the list of labels)
    n: Optional[int] = None      # print order: the n-th label job (1-based)


@dataclass
class Cut:
    at_mm: float              # distance from the start of the strip
    how: str                  # lever cuts: "end" (after the feed) | "pause" (printer stops and asks)
                              # scissors: "mark" (at the printed dots) | "trim" (required, nothing
                              # printed) | "guide" (optional, nothing printed)
    note: str = ""
    copy: Optional[int] = None
    n: Optional[int] = None   # label job this cut belongs to (1-based)


@dataclass
class TapeLayout:
    margin: str
    cutting: bool
    copies: int               # copies of each design
    label_mm: float           # length of the first design
    segments: list[Segment] = field(default_factory=list)
    cuts: list[Cut] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    confirmed: bool = False
    cut_chain: bool = True
    designs: int = 1          # number of different labels (more than 1 for a list)
    joined: bool = False      # all labels sent as one job (one strip)

    @property
    def labels(self) -> int:
        """Label jobs sent to the printer (designs x copies)."""
        return self.designs * self.copies

    @property
    def total_mm(self) -> float:
        return round(sum(s.mm for s in self.segments), 1)

    @property
    def waste_mm(self) -> float:
        return round(sum(s.mm for s in self.segments if s.kind == "waste"), 1)

    @property
    def pieces(self) -> int:
        """Labels you end up holding (waste pieces not counted)."""
        return 1 if self.margin == "chain" and not self.cut_chain else self.labels

    def to_dict(self) -> dict:
        d = asdict(self)          # cuts stay in the order you make them
        d.update(total_mm=self.total_mm, waste_mm=self.waste_mm, cut_count=len(self.cuts),
                 pieces=self.pieces, labels=self.labels, feed_mm=FEED_MM)
        return d


def layout(label_mm: Union[float, Sequence[float]], copies: int = 1, margin: str = "medium",
           cutting: bool = False, cut_chain: bool = True, joined: bool = False) -> TapeLayout:
    """Predict the tape for app jobs: ``copies`` of each label, in order.

    ``label_mm`` is one length, or a list of lengths for a list of different labels (each
    printed ``copies`` times before the next, as separate jobs). With ``joined`` all labels
    are sent as one job: they come out back to back as one strip, to cut apart with scissors
    (the manual's advice for different labels), and only one piece of feed tape is used."""
    margin = (margin or "medium").lower()
    if margin not in MARGINS:
        raise ValueError(f"margin must be one of {', '.join(MARGINS)}")
    copies = max(1, int(copies))
    lengths = [label_mm] if isinstance(label_mm, (int, float)) else list(label_mm)
    if not lengths:
        raise ValueError("no labels")
    lengths = [round(float(x), 1) for x in lengths]
    t = TapeLayout(margin, bool(cutting), copies, lengths[0], cut_chain=cut_chain, designs=len(lengths),
                   joined=bool(joined) and margin != "chain")
    jobs = [(item, c + 1, L) for item, L in enumerate(lengths) for c in range(copies)]
    pos = 0.0

    def add(seg: Segment) -> None:
        nonlocal pos
        t.segments.append(seg)
        pos = round(pos + seg.mm, 1)

    def label(n: int, item: int, copy: int, L: float, mark: bool = False) -> None:
        add(Segment("label", L, copy=copy, mark=mark, item=item, n=n))

    if margin == "chain":
        if cutting:
            t.warnings.append('Cutting is on, which the printer does not allow with Chain margins '
                              '(it shows "Invalid"). Turn cutting off or change the label margin.')
        add(Segment("waste", FEED_MM, note="feed distance; cut it off"))
        start = pos
        bounds = []
        for n, (item, copy, L) in enumerate(jobs, 1):
            label(n, item, copy, L)
            if n < len(jobs):
                bounds.append((pos, n))
        t.cuts.append(Cut(pos, "end", 'after "Feed OK?", push the cutter lever'))
        t.cuts.append(Cut(start, "trim", "cut off the feed tape"))
        if cut_chain:
            t.cuts += [Cut(b, "guide", "cut here if you want separate labels", n=n) for b, n in bounds]
        return t

    if t.joined:
        # one job: feed (and the cut prompt, or the printed mark) once, then labels back to back
        if margin == "wide":
            add(Segment("lead", FEED_MM, note="24 mm margin, part of the strip"))
        else:
            add(Segment("waste", FEED_MM, note="feed distance" if cutting else "feed distance; cut it off"))
            if cutting:
                t.cuts.append(Cut(pos, "pause", "printer stops: cut, then press Enter"))
        start = pos
        bounds = []
        for n, (item, copy, L) in enumerate(jobs, 1):
            label(n, item, copy, L, mark=n == 1 and margin != "wide" and not cutting)
            if n < len(jobs):
                bounds.append((pos, n))
        t.cuts.append(Cut(pos, "end", "cut at the cutter after the feed"))
        if margin != "wide" and not cutting:
            t.cuts.append(Cut(start, "mark", "trim the feed tape off at the printed dots"))
        t.cuts += [Cut(b, "trim", "cut here with scissors to separate the labels", n=n) for b, n in bounds]
        return t

    if margin == "wide":
        for n, (item, copy, L) in enumerate(jobs, 1):
            add(Segment("lead", FEED_MM, copy=copy, note="24 mm margin, part of the label", item=item, n=n))
            label(n, item, copy, L)
            t.cuts.append(Cut(pos, "end", "cut at the cutter after the feed", copy=copy, n=n))
        if cutting:
            t.warnings.append("The manual describes Cutting for Medium and Narrow margins only; "
                              "with Wide margins this preview assumes it changes nothing.")
        return t

    # medium / narrow
    if cutting:
        # Each app job starts with its own 24 mm feed (seen on a TH110 printing a list: 24 mm of
        # blank tape between labels). The printer's own multi-copy printing avoids that, but it
        # only exists on the keyboard. Joined strips (above) avoid it for app jobs.
        for n, (item, copy, L) in enumerate(jobs, 1):
            add(Segment("waste", FEED_MM, note="feed distance", item=item, n=n))
            t.cuts.append(Cut(pos, "pause", "printer stops: cut off the feed tape, then press Enter", copy=copy, n=n))
            label(n, item, copy, L)
            t.cuts.append(Cut(pos, "end", "cut at the cutter after the feed", copy=copy, n=n))
    else:
        for n, (item, copy, L) in enumerate(jobs, 1):
            add(Segment("waste", FEED_MM, note="feed distance; cut it off"))
            label(n, item, copy, L, mark=True)
            t.cuts.append(Cut(pos, "end", "cut at the cutter after the feed", copy=copy, n=n))
            t.cuts.append(Cut(round(pos - L, 1), "mark", "trim the feed tape off at the printed dots",
                              copy=copy, n=n))
        t.confirmed = len(jobs) == 1   # matches the measured single-copy test print
    return t
