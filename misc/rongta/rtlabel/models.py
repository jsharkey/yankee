"""Printer model profiles.

The official app treats TM95, TD210 and TH110 identically on the wire: the same ODM
type (0x1C, ``rh.o0.y``), the same print branch (``hi.j.l`` in
PrintEntryActivity.printOneCopy), the same tape geometry (``hi.a.c``) and the same
30–300 mm label-length limits (``hi.a.a``). Values the printer reports at connect
time (``widthMaxDot``, ``dpi``, ``pBuffLength``) override the defaults here.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Optional

from .protocol import ODM_TAPE


@dataclass(frozen=True)
class Model:
    id: str
    name: str
    odm: int = ODM_TAPE
    head_dots: int = 96                 # default until the printer reports widthMaxDot
    min_length_mm: float = 30.0
    max_length_mm: float = 300.0
    tapes_mm: tuple = (12.0, 9.0, 6.0, 3.5)

    def matches(self, bt_name: str) -> bool:
        # same pattern the app builds for each model (rh.o0.f)
        return re.match(rf"^{self.id}[A-Z0-9]{{0,3}}([-_ ].*)?$", (bt_name or "").strip().upper()) is not None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["tapes_mm"] = list(self.tapes_mm)
        return d


MODELS = {m.id: m for m in (
    Model("TH110", "Rongta TH110"),
    Model("TM95", "Rongta TM95"),
    Model("TD210", "Rongta TD210"),
)}
DEFAULT = MODELS["TH110"]


def detect(*names: Optional[str]) -> Model:
    """Pick a profile from the Bluetooth name, DevName or devProdType."""
    for n in names:
        if not isinstance(n, str):      # TH110 reports devProdType as a number (2)
            continue
        for m in MODELS.values():
            if n and (m.matches(n) or n.strip().upper().startswith(m.id)):
                return m
    return DEFAULT


def get(model_id: Optional[str]) -> Model:
    return MODELS.get((model_id or "").upper(), DEFAULT)
