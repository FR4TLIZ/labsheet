"""Presentation helpers shared by the review screen and the before/after sheet."""

import re

from labsheet.analytes import Dictionary
from labsheet.models import Flag, FlagCode, Measurement

DOCUMENT_REASON = "Review required: document is flagged (see warning above)."
REVIEWED_ACKNOWLEDGED = "Confirmed after checking the flagged document against the original."
REVIEWED_NOT_ACKNOWLEDGED = "Confirmed individually; document warning not acknowledged."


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


def pretty_unit(unit: str | None) -> str | None:
    """Unit for display: superscripts and a dot in 1.73 ("kg/m2" -> "kg/m²",
    "ml/min/1,73m²" -> "ml/min/1.73 m²", "x10^6/ml" -> "×10⁶/ml")."""
    if not unit:
        return unit
    u = unit.strip()
    u = re.sub(r"1,73", "1.73", u)
    u = re.sub(r"m(?:\^?2|²)(?![0-9])", "m²", u)
    u = re.sub(r"1\.73\s*m²", "1.73 m²", u)
    u = re.sub(r"^[xX×]\s*10\^?6", "×10⁶", u)
    u = re.sub(r"^10\^?6", "10⁶", u)
    return u


def fmt_number(x: float, decimals: int) -> str:
    s = f"{x:.{decimals}f}"
    return s[1:] if re.fullmatch(r"-0(\.0+)?", s) else s


def reference(m: Measurement, d: Dictionary, decimals: int) -> str:
    """Reference range in the same unit as the computed value, with a dot; as printed if unreadable."""
    if not (m.analyte and m.unit == d.analytes[m.analyte].unit):
        # Not converted: the range as printed, with a dot and a plain hyphen.
        s = re.sub(r"(\d),(\d)", r"\1.\2", m.ref_raw or "")
        return re.sub(r"\s*[–—-]\s*", "-", s).strip()
    lo, hi = m.ref_low_canonical, m.ref_high_canonical
    if lo is not None and hi is not None:
        return f"{fmt_number(lo, decimals)}-{fmt_number(hi, decimals)}"
    if hi is not None:
        return f"< {fmt_number(hi, decimals)}"
    if lo is not None:
        return f"> {fmt_number(lo, decimals)}"
    return m.ref_raw or ""


def _sentence(text: str) -> str:
    text = text.strip()
    return text if not text or text[-1] in ".!?" else text + "."


def reasons(m: Measurement, d: Dictionary, doc_flags: list[Flag] | None = None) -> list[str]:
    """Why this value needs a look, as full sentences: critical threshold and its own flags.
    Document flags are explained once, in the warning above the table; a value flagged only because
    of them gets one short line pointing there."""
    out: list[str] = []
    if m.analyte and m.value_canonical is not None and m.unit == d.analytes[m.analyte].unit:
        a = d.analytes[m.analyte]
        unit = pretty_unit(a.unit)
        if a.critical_low is not None and m.value_canonical < a.critical_low:
            out.append(f"Below configured critical threshold {fmt_number(a.critical_low, a.display_decimals)} {unit}.")
        if a.critical_high is not None and m.value_canonical > a.critical_high:
            out.append(f"Above configured critical threshold {fmt_number(a.critical_high, a.display_decimals)} {unit}.")
    out += [_sentence(f.message) for f in m.flags]
    if not out and doc_flags:
        if m.status in ("confirmed", "corrected"):
            out.append(REVIEWED_ACKNOWLEDGED if m.flag_acknowledged else REVIEWED_NOT_ACKNOWLEDGED)
        else:
            out.append(DOCUMENT_REASON)
    return out


def measurement_display(m: Measurement, d: Dictionary, doc_flags: list[Flag] | None = None) -> dict:
    """Everything the review screen shows for one value, besides the raw fields."""
    dec = value_decimals(m, d)
    return {
        "reasons": reasons(m, d, doc_flags),
        "review_note": m.review_note,
        "decimals": dec,
        "name": d.analytes[m.analyte].name if m.analyte else m.raw_name,
        "raw_name": m.raw_name,
        "in_dictionary": m.analyte is not None,
        "unit": pretty_unit(m.unit_raw),
        "canonical_unit": pretty_unit(m.unit),
        "reference": reference(m, d, dec),
    }


HIDDEN_KIND = {"white": "white text", "tiny": "microscopic font", "off_page": "outside the page"}


def document_warning(doc) -> dict | None:
    """The warning shown above a flagged document: what was found and where, what was sent to the
    model, and what it means. None for a document without document-level flags."""
    if not doc.doc_flags:
        return None
    items, boxes = [], []
    for f in doc.doc_flags:
        if f.code == FlagCode.HIDDEN_TEXT:
            details = [f"Page {e.page}, {HIDDEN_KIND.get(e.kind, 'invisible text')}: “{e.text}”" for e in f.evidence]
            boxes += [{"page": e.page, "bbox": e.bbox} for e in f.evidence if e.bbox]
            items.append({"code": f.code.value, "title": "Hidden text found.", "details": details or [_sentence(f.message)]})
        elif f.code == FlagCode.SUSPECTED_INJECTION:
            details = [f"In {'hidden' if e.kind == 'hidden' else 'visible'} text on page {e.page}: “{e.text}”"
                       for e in f.evidence]
            items.append({"code": f.code.value, "title": "Text that looks like instructions to an AI system.",
                          "details": details or [_sentence(f.message)]})
        else:
            items.append({"code": f.code.value, "title": "An extraction pass failed.", "details": [_sentence(f.message)]})
    has_hidden = any(f.code == FlagCode.HIDDEN_TEXT for f in doc.doc_flags)
    if doc.input_sent_to_model == "text":
        sent = ("Hidden text was removed before sending; the visible text was sent masked." if has_hidden
                else "The visible text was sent masked.")
    elif doc.input_sent_to_model == "image+ocr":
        sent = "The masked page image and its OCR text were sent."
    else:
        sent = "Nothing was sent to the model."
    return {"items": items, "sent": sent, "boxes": boxes,
            "consequence": "Because of this, every value in this document needs review."}
