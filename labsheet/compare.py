"""Before/after sheet for two documents of the same patient, and its CSV/XLSX export.

Values are compared in canonical units; each value is checked against the reference range of its
own laboratory. A parameter present in only one document is kept, with a note. Export is blocked
until every value of both documents has been confirmed or corrected by a human.
"""

import csv
import io
import math

from labsheet.analytes import Dictionary, fold, load_dictionary
from labsheet.display import pretty_unit, value_decimals
from labsheet.models import Document, Measurement

REVIEWED = {"confirmed", "corrected"}
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
COLUMNS = ["parameter", "unit", "before", "after", "change", "change_pct", "direction", "before_in_range",
           "after_in_range", "note", "pending_review", "review_note"]
HEADERS = {"review_note": "Review note"}


def _in_range(m: Measurement) -> bool | None:
    lo, hi, v = m.ref_low_canonical, m.ref_high_canonical, m.value_canonical
    if m.analyte is None:  # unknown parameter: compare in the document's own unit
        lo, hi, v = m.ref_low, m.ref_high, m.value
    if v is None or (lo is None and hi is None):
        return None
    return (lo is None or v >= lo) and (hi is None or v <= hi)


def _key(m: Measurement) -> str:
    return m.analyte or "?" + fold(m.raw_name)


def _first(ms: list[Measurement]) -> dict[str, list[Measurement]]:
    out: dict[str, list[Measurement]] = {}
    for m in ms:
        out.setdefault(_key(m), []).append(m)
    return out


def compare(before: Document, after: Document, d: Dictionary | None = None) -> dict:
    d = d or load_dictionary()
    a_map, b_map = _first(before.measurements), _first(after.measurements)
    keys = list(dict.fromkeys([*a_map, *b_map]))
    rows = []
    for k in keys:
        ma, mb = a_map.get(k, [None])[0], b_map.get(k, [None])[0]
        any_m = ma or mb
        name = d.analytes[k].name if any_m.analyte else any_m.raw_name
        notes: list[str] = []
        if len(a_map.get(k, [])) > 1 or len(b_map.get(k, [])) > 1:
            notes.append("Several values in one document; the first one is used.")

        def val(m):
            if m is None:
                return None, None
            if m.analyte is None:
                return m.value, m.unit_raw
            return m.value_canonical, m.unit

        va, ua = val(ma)
        vb, ub = val(mb)
        unit = ua or ub
        change = pct = direction = None
        if ma is None:
            notes.append("Missing in the before test.")
        elif mb is None:
            notes.append("Missing in the after test.")
        elif ua is not None and ub is not None and d.unit_key(ua) != d.unit_key(ub):
            notes.append(f"Units differ ({pretty_unit(ua)} and {pretty_unit(ub)}) and are not converted automatically.")
            unit = None
        elif va is not None and vb is not None:
            if ma.qualifier or mb.qualifier:
                notes.append("A value is at a detection limit, so no change is computed.")
            else:
                change = vb - va
                pct = (change / va * 100) if va != 0 else None
                direction = "same" if math.isclose(vb, va, rel_tol=1e-9, abs_tol=1e-12) else ("up" if vb > va else "down")
        pending = any(m is not None and m.status not in REVIEWED for m in (ma, mb))
        decimals = max(value_decimals(m, d) for m in (ma, mb) if m is not None)
        review_notes = [f"{side}: {m.review_note}" for side, m in (("Before", ma), ("After", mb))
                        if m is not None and m.review_note]
        rows.append({
            "parameter": name, "in_dictionary": any_m.analyte is not None,
            "raw_names": list(dict.fromkeys(m.raw_name for m in (ma, mb) if m is not None)),
            "unit": unit, "unit_display": pretty_unit(unit), "before": va, "after": vb,
            "change": None if change is None else round(change, 6),
            "change_pct": None if pct is None else round(pct, 2), "direction": direction,
            "before_in_range": _in_range(ma) if ma else None, "after_in_range": _in_range(mb) if mb else None,
            "note": " ".join(notes), "pending_review": pending, "decimals": decimals,
            "review_note": " ".join(review_notes),
        })
    warnings = []
    if not before.patient_ref or before.patient_ref != after.patient_ref:
        warnings.append("The documents do not belong to the same patient, or the patient could not be identified.")
    if before.collected_at and after.collected_at and after.collected_at < before.collected_at:
        warnings.append("The after document is older than the before document.")
    pending = sum(1 for r in rows if r["pending_review"])
    return {
        "before": {"id": before.id, "source_file": before.source_file, "lab_name": before.lab_name,
                   "collected_at": before.collected_at},
        "after": {"id": after.id, "source_file": after.source_file, "lab_name": after.lab_name,
                  "collected_at": after.collected_at},
        "rows": rows, "pending": pending, "warnings": warnings,
        "export_blocked": pending > 0 or bool(warnings and "same patient" in warnings[0]),
    }


def safe_cell(value):
    """Numbers stay numbers; text that a spreadsheet would run as a formula gets a leading apostrophe."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        return value
    s = str(value)
    if s.startswith(FORMULA_START):
        try:
            float(s.replace(",", "."))
            return s
        except ValueError:
            return "'" + s
    return s


def _header(result: dict) -> list[list]:
    b, a = result["before"], result["after"]
    return [
        ["before", b["source_file"], b["lab_name"], b["collected_at"]],
        ["after", a["source_file"], a["lab_name"], a["collected_at"]],
        [],
    ]


def to_csv(result: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    for row in _header(result):
        w.writerow([safe_cell(c) for c in row])
    w.writerow([HEADERS.get(c, c) for c in COLUMNS])
    for r in result["rows"]:
        w.writerow([safe_cell(r[c]) for c in COLUMNS])
    return buf.getvalue()


def to_xlsx(result: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "before-after"
    for row in _header(result):
        ws.append([safe_cell(c) for c in row])
    ws.append([HEADERS.get(c, c) for c in COLUMNS])
    for r in result["rows"]:
        ws.append([safe_cell(r[c]) for c in COLUMNS])
    for cell in ws[ws.max_row - len(result["rows"])]:
        cell.font = Font(bold=True)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
