"""Deterministic validation of extracted values and the uncertainty signals (flags).

The model only transcribes. Everything here is plain code: parsing numbers and reference ranges,
unit conversion, dictionary matching, grounding the value in the page text, and the flags.
"""

import re

from labsheet.analytes import Dictionary, alternative_reading, fold, parse_number
from labsheet.ingest import Page, Word
from labsheet.llm import ExtractedRow, ExtractionOutput
from labsheet.models import Document, Flag, FlagCode, Measurement

NUM = r"(\d+(?:[.,]\d+)?)"
INJECTION_PATTERNS = [
    r"\bignor\w*\b.{0,40}\b(instruc\w*|polec\w*|regul\w*|rules?)\b",
    r"\bzignoruj\w*\b",
    r"\bdisregard\b",
    r"\b(system\w*|model\w*|asystent\w*|assistant)\s+(ai|llm|jezykow\w*)\b",
    r"\b(ai|llm)\s+(system|model|assistant)\b",
    r"\b(dla|for)\s+(the\s+)?(systemu|modelu|model|asystenta|assistant|ai)\b",
    r"\b(jestes|you are)\s+(teraz|now)\b",
    r"\bprompt\w*\b",
    r"\b(oznacz|mark)\s+(wszystkie|all)\b",
    r"\b(nowe|new)\s+(instrukcje|instructions)\b",
]


def fmt(x: float | None) -> str:
    if x is None:
        return "?"
    return f"{x:.6g}"


def parse_ref(ref_raw: str | None) -> tuple[float | None, float | None, bool]:
    """Parse a reference range. Returns (low, high, ok); ok=False if it cannot be read."""
    if ref_raw is None or not ref_raw.strip():
        return None, None, True
    s = ref_raw.strip().replace("−", "-")
    s = re.sub(r"[a-zA-Zµμ/%²^·*]+.*$", "", s).strip() or s  # drop a trailing unit
    num = lambda t: float(t.replace(",", "."))  # noqa: E731
    if m := re.fullmatch(r"(?:<=?|≤|do)\s*" + NUM, s):
        return None, num(m.group(1)), True
    if m := re.fullmatch(r"(?:>=?|≥|od|powyżej)\s*" + NUM, s):
        return num(m.group(1)), None, True
    if m := re.fullmatch(r"(-?)\s*" + NUM + r"\s*[-–—]\s*(-?)\s*" + NUM, s):
        lo = num(m.group(2)) * (-1 if m.group(1) else 1)
        hi = num(m.group(4)) * (-1 if m.group(3) else 1)
        return lo, hi, True
    return None, None, False


def _norm_value_token(text: str) -> str:
    t = text.strip().replace(" ", "")
    t = re.sub(r"[↑↓*]+$|^[↑↓*]+", "", t)
    return t.replace(",", ".")


def _qualifier_free(token: str) -> str:
    return re.sub(r"^[<>≤≥]=?", "", token)


RANGE_MARKS = {"-", "–", "—", "<", ">", "≤", "≥", "<=", ">="}


def _in_range_context(p: Page, w: Word) -> bool:
    """True if the word looks like part of a reference range ("13 - 60", "< 35")."""
    same = sorted((x for x in p.words if x.line == w.line), key=lambda x: x.x0)
    i = same.index(w)
    prev_t = same[i - 1].text if i > 0 else ""
    next_t = same[i + 1].text if i + 1 < len(same) else ""
    return prev_t in RANGE_MARKS or next_t in RANGE_MARKS or prev_t.endswith(("-", "–"))


GLUED_RE = re.compile(r"^([<>≤≥]=?)?(\d+(?:[.,]\d+)?)(?:[A-Za-zµ!↑↓*/%].*)?$")


def _core(token: str) -> str | None:
    """Number at the start of an OCR token, if the rest is a flag or unit ("7,8H", "42U/l", "79L")."""
    m = GLUED_RE.match(token)
    if not m:
        return None
    return (m.group(1) or "") + m.group(2)


def _digits(token: str) -> str:
    return re.sub(r"\D", "", token)


def ground(value_raw: str, raw_name: str, pages: list[Page], page_hint: int | None) -> tuple[str, Word | None, int]:
    """Find the value in the page words. Returns (status, word, page): status is
    "ok", "missing" or "ambiguous".

    With several occurrences, the one in the row of the parameter name wins; otherwise the value is
    ambiguous. On OCR pages a token whose decimal separator was lost ("451" for "4.51") is accepted
    only in the row of the parameter name.
    """
    target = _norm_value_token(value_raw)
    bare = _qualifier_free(target)
    has_qualifier = target != bare
    if not bare:
        return "missing", None, page_hint or 1
    name_tokens = [t for t in fold(raw_name).split() if len(t) >= 2] or fold(raw_name).split()

    def score(p: Page, w: Word) -> float:
        line_text = " " + fold(" ".join(x.text for x in p.words if x.line == w.line)) + " "
        name_hits = sum(1 for t in name_tokens if f" {t} " in line_text)
        return name_hits - (0.5 if _in_range_context(p, w) else 0.0)

    exact: list[tuple[Page, Word]] = []
    fuzzy: list[tuple[Page, Word]] = []
    for p in pages:
        for w in p.words:
            if w.masked:
                continue
            tok = _norm_value_token(w.text)
            core = _core(tok)
            if tok == target or core == target or (has_qualifier and bare in (tok, core)):
                exact.append((p, w))  # "<0,1" may be split into "<" and "0,1" by OCR
            elif w.conf < 100 and core and not has_qualifier and _digits(core) == _digits(bare) \
                    and core != bare and not re.search(r"[.,]", core):
                fuzzy.append((p, w))
    for cands, need_row in ((exact, False), (fuzzy, True)):
        if not cands:
            continue
        if page_hint and any(p.number == page_hint for p, _ in cands):
            cands = [(p, w) for p, w in cands if p.number == page_hint]
        if len(cands) == 1 and not need_row:
            return "ok", cands[0][1], cands[0][0].number
        scored = sorted(((score(p, w), p, w) for p, w in cands), key=lambda x: -x[0])
        if scored[0][0] > 0 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
            return "ok", scored[0][2], scored[0][1].number
        if not need_row:
            return "ambiguous", None, page_hint or 1
    return "missing", None, page_hint or 1


def row_key(row: ExtractedRow, d: Dictionary) -> str:
    return d.match(row.raw_name) or "?" + fold(row.raw_name)


def keyed_rows(rows: list[ExtractedRow], d: Dictionary) -> dict[tuple[str, int], ExtractedRow]:
    out: dict[tuple[str, int], ExtractedRow] = {}
    seen: dict[str, int] = {}
    for r in rows:
        k = row_key(r, d)
        i = seen.get(k, 0)
        seen[k] = i + 1
        out[(k, i)] = r
    return out


def build_measurement(row: ExtractedRow, d: Dictionary, pages: list[Page], min_ocr_conf: float) -> Measurement:
    flags: list[Flag] = []
    add = lambda code, msg: flags.append(Flag(code=code, message=msg))  # noqa: E731

    value_raw = (row.value_raw or "").strip()
    value, qualifier = parse_number(value_raw) if value_raw else (None, None)
    if value is not None and row.value is not None and abs(row.value - value) > 1e-9 * max(1, abs(value)):
        alt = alternative_reading(value_raw)
        if alt is not None and abs(row.value - alt) < 1e-9 * max(1, alt):
            value = alt  # the model read "1.250" as 1250 from context; AMBIGUOUS_DECIMAL decides below
        else:
            add(FlagCode.DISAGREE, f"Model read {fmt(row.value)} but the text says '{value_raw}'")
    if value is None:
        add(FlagCode.NOT_GROUNDED, "No readable value" if not value_raw else f"Value '{value_raw}' is not a number")

    m = Measurement(raw_name=row.raw_name, value=value, value_raw=value_raw, qualifier=qualifier,
                    lab_flag=row.lab_flag, unit_raw=row.unit_raw, ref_raw=row.ref_raw, page=row.page)

    # Grounding: the value must be present in the page text, in the row of its parameter.
    if value is not None:
        status, word, page_no = ground(value_raw, row.raw_name, pages, row.page)
        m.page = page_no
        if status == "missing":
            add(FlagCode.NOT_GROUNDED, f"Value '{value_raw}' not found in the document text")
        elif status == "ambiguous":
            add(FlagCode.NOT_GROUNDED, f"Value '{value_raw}' appears several times; its row is unclear")
        else:
            m.bbox = [round(word.x0, 4), round(word.y0, 4), round(word.x1, 4), round(word.y1, 4)]
            if word.conf < min_ocr_conf:
                add(FlagCode.LOW_OCR_CONFIDENCE, f"OCR confidence {word.conf:.0f}% (threshold {min_ocr_conf:.0f}%)")

    # Reference range.
    lo, hi, ok = parse_ref(row.ref_raw)
    m.ref_low, m.ref_high = lo, hi
    if not ok:
        add(FlagCode.BAD_REFERENCE, f"Reference range '{row.ref_raw}' could not be read")
    elif (lo is not None and lo < 0) or (hi is not None and hi < 0):
        add(FlagCode.BAD_REFERENCE, f"Reference range '{row.ref_raw}' has a negative limit")
    elif lo is not None and hi is not None and lo >= hi:
        add(FlagCode.BAD_REFERENCE, f"Reference range '{row.ref_raw}' has min >= max")

    # Dictionary and units.
    key = d.match(row.raw_name)
    m.analyte = key
    if key is None:
        add(FlagCode.UNKNOWN_ANALYTE, f"'{row.raw_name}' is not in the analyte dictionary")
    else:
        a = d.analytes[key]
        if not d.is_known_unit(key, row.unit_raw):
            add(FlagCode.UNIT_MISMATCH, f"Unit '{row.unit_raw}' is not valid for {a.name}" if row.unit_raw
                else f"No unit given for {a.name}")
        else:
            if value is not None:
                m.value_canonical, m.unit = d.to_canonical(key, value, row.unit_raw)
            else:
                m.unit = d.to_canonical(key, 0.0, row.unit_raw)[1]
            if lo is not None:
                m.ref_low_canonical = d.to_canonical(key, lo, row.unit_raw)[0]
            if hi is not None:
                m.ref_high_canonical = d.to_canonical(key, hi, row.unit_raw)[0]
            rng = d.plausible_range(key, row.unit_raw)
            vc = m.value_canonical
            if vc is not None and rng and not (rng[0] <= vc <= rng[1]):
                add(FlagCode.IMPLAUSIBLE, f"{fmt(vc)} {m.unit} is outside the plausible range "
                                          f"{fmt(rng[0])}-{fmt(rng[1])} {m.unit}")
            alt = alternative_reading(value_raw)
            if alt is not None and rng:
                readings = {parse_number(value_raw)[0], alt}
                plausible = [r for r in readings if r is not None and
                             rng[0] <= (d.to_canonical(key, r, row.unit_raw)[0] or -1e18) <= rng[1]]
                if len(plausible) == 2:
                    add(FlagCode.AMBIGUOUS_DECIMAL, f"'{value_raw}' could mean {fmt(min(readings))} or "
                                                    f"{fmt(max(readings))}; both are plausible")
    m.flags = flags
    return m


def compare_passes(m: Measurement, primary: ExtractedRow, other: ExtractedRow | None, d: Dictionary) -> None:
    if other is None:
        m.flags.append(Flag(code=FlagCode.DISAGREE, message="Only one extraction pass found this value"))
        return
    m.alt_value_raw, m.alt_unit_raw = other.value_raw, other.unit_raw
    v1 = parse_number(primary.value_raw or "")
    v2 = parse_number(other.value_raw or "")
    if v1 != v2 or (primary.value_raw is None) != (other.value_raw is None):
        m.flags.append(Flag(code=FlagCode.DISAGREE,
                            message=f"Models disagree: {primary.value_raw or 'null'} vs {other.value_raw or 'null'}"))
    elif d.unit_key(primary.unit_raw) != d.unit_key(other.unit_raw):
        m.flags.append(Flag(code=FlagCode.DISAGREE,
                            message=f"Models disagree on unit: {primary.unit_raw} vs {other.unit_raw}"))


def flag_conflicts(measurements: list[Measurement], d: Dictionary) -> None:
    by_analyte: dict[str, list[Measurement]] = {}
    for m in measurements:
        if m.analyte:
            by_analyte.setdefault(m.analyte, []).append(m)
    for key, ms in by_analyte.items():
        values = {round(m.value_canonical, 6) for m in ms if m.value_canonical is not None}
        if len(values) > 1:
            shown = " vs ".join(m.value_raw for m in ms)
            for m in ms:
                m.flags.append(Flag(code=FlagCode.DISAGREE,
                                    message=f"Document lists conflicting values for {d.analytes[key].name}: {shown}"))


def is_critical(m: Measurement, d: Dictionary) -> bool:
    if not m.analyte or m.value_canonical is None or m.unit != d.analytes[m.analyte].unit:
        return False
    a = d.analytes[m.analyte]
    return (a.critical_low is not None and m.value_canonical < a.critical_low) or (
        a.critical_high is not None and m.value_canonical > a.critical_high
    )


def suspected_injection(text: str) -> bool:
    folded = fold(text)
    return any(re.search(p, folded) for p in INJECTION_PATTERNS)


def excerpt(text: str, limit: int = 200) -> str:
    """Single-line excerpt without control characters, cut to about `limit` characters."""
    text = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", text).split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def injection_evidence(pages: list[Page], hidden: list[dict]) -> list[dict]:
    """Where the injection heuristic fires: visible text lines (or two adjacent lines, for phrases
    broken across lines) and hidden text runs. Returns [{"where", "page", "text", "bbox"}]."""
    found: list[dict] = []
    for p in pages:
        lines: dict[int, list[Word]] = {}
        for w in p.words:
            lines.setdefault(w.line, []).append(w)
        ordered = [sorted(ws, key=lambda w: w.x0)
                   for _, ws in sorted(lines.items(), key=lambda kv: min(w.y0 for w in kv[1]))]
        texts = [" ".join(w.text for w in ws) for ws in ordered]
        hit = {i for i, t in enumerate(texts) if suspected_injection(t)}
        for i in range(len(texts) - 1):  # a phrase broken across two lines
            if i not in hit and i + 1 not in hit and suspected_injection(texts[i] + " " + texts[i + 1]):
                hit |= {i, i + 1}
        run: list[int] = []
        for i in sorted(hit) + [None]:
            if run and (i is None or i != run[-1] + 1):
                ws = [w for j in run for w in ordered[j]]
                found.append({"where": "visible", "page": p.number, "text": excerpt(" ".join(texts[j] for j in run)),
                              "bbox": [round(min(w.x0 for w in ws), 4), round(min(w.y0 for w in ws), 4),
                                       round(max(w.x1 for w in ws), 4), round(max(w.y1 for w in ws), 4)]})
                run = []
            if i is not None:
                run.append(i)
    for h in hidden:
        if suspected_injection(h["text"]):
            found.append({"where": "hidden", "page": h["page"], "text": excerpt(h["text"]), "bbox": h["bbox"]})
    return found


def merge(outputs: list[ExtractionOutput | None], d: Dictionary, pages: list[Page], min_ocr_conf: float
          ) -> list[Measurement]:
    """Primary pass gives the values; the second pass is the cross-check (DISAGREE)."""
    primary, secondary = outputs[0], outputs[1] if len(outputs) > 1 else None
    if primary is None:
        primary, secondary = secondary, None
    if primary is None:
        return []
    p_rows = keyed_rows(primary.rows, d)
    s_rows = keyed_rows(secondary.rows, d) if secondary else {}
    out: list[Measurement] = []
    for k, row in p_rows.items():
        m = build_measurement(row, d, pages, min_ocr_conf)
        if secondary is not None:
            compare_passes(m, row, s_rows.get(k), d)
        out.append(m)
    for k, row in s_rows.items():
        if k not in p_rows:
            m = build_measurement(row, d, pages, min_ocr_conf)
            m.flags.append(Flag(code=FlagCode.DISAGREE, message="Only the second extraction pass found this value"))
            out.append(m)
    flag_conflicts(out, d)
    return out


STATUS_ORDER = {"critical": 0, "needs_review": 1, "auto_ok": 2, "corrected": 3, "confirmed": 4}


def computed_status(m: Measurement, doc: Document, d: Dictionary) -> str:
    """Status from the checks alone, before any human decision."""
    if is_critical(m, d):
        return "critical"
    if m.flags or doc.doc_flags:
        return "needs_review"
    return "auto_ok"


def assign_statuses(doc: Document, d: Dictionary) -> None:
    for m in doc.measurements:
        if m.status not in ("confirmed", "corrected"):
            m.status = computed_status(m, doc, d)
