"""Presentation helpers shared by the review screen and the before/after sheet."""

import re

from labsheet.analytes import Dictionary
from labsheet.models import Measurement


def raw_decimals(value_raw: str | None) -> int:
    """Number of digits after the decimal separator as printed ("5,20" -> 2, "<0,1" -> 1)."""
    m = re.search(r"[.,](\d+)\s*$", value_raw or "")
    return len(m.group(1)) if m else 0


def value_decimals(m: Measurement, d: Dictionary) -> int:
    """Decimals for values computed for this measurement (canonical value, sheet values)."""
    if m.analyte:
        a = d.analytes[m.analyte]
        if m.unit == a.unit:
            return a.display_decimals
        u = d.unit_key(m.unit_raw)
        if u in a.unconvertible:
            return a.decimals.get(u, raw_decimals(m.value_raw))
    return raw_decimals(m.value_raw)
