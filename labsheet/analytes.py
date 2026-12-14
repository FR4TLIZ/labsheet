"""Analyte dictionary: name matching, unit normalization and conversion to canonical units."""

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

DEFAULT_DICTIONARY = Path(__file__).resolve().parent.parent / "data" / "analytes.yaml"


@dataclass(frozen=True)
class Analyte:
    key: str
    name: str
    synonyms: tuple[str, ...]
    synonyms_en: tuple[str, ...]
    unit: str  # canonical unit as displayed
    units: dict[str, tuple[float, float]]  # normalized unit -> (a, b): canonical = a * value + b
    plausible: tuple[float, float]
    display_decimals: int = 2
    unconvertible: dict[str, tuple[float, float]] = field(default_factory=dict)
    critical_low: float | None = None
    critical_high: float | None = None
    decimals: dict[str, int] = field(default_factory=dict)

    @property
    def unit_key(self) -> str:
        return normalize_unit_key(self.unit)


def fold(text: str) -> str:
    """Lowercase, strip accents and collapse everything except letters/digits to single spaces."""
    text = text.replace("ł", "l").replace("Ł", "L")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^0-9a-zA-Z]+", " ", text.lower())
    return text.strip()


def normalize_unit_key(unit: str) -> str:
    """Normalize spelling of a unit: lowercase, no spaces, one micro sign, '2' for '²'."""
    u = unit.strip().lower().replace(" ", "")
    u = u.replace("μ", "µ").replace("²", "2")
    return u


class Dictionary:
    def __init__(self, data: dict):
        self.analytes: dict[str, Analyte] = {}
        self.profiles: dict[str, list[str]] = data.get("profiles", {})
        self.unit_aliases = {normalize_unit_key(k): v for k, v in (data.get("unit_aliases") or {}).items()}
        self._by_name: dict[str, str] = {}
        for key, a in data["analytes"].items():
            crit = a.get("critical") or {}
            analyte = Analyte(
                key=key,
                name=a["name"],
                synonyms=tuple(a["synonyms"]),
                synonyms_en=tuple(a.get("synonyms_en") or ()),
                unit=a["unit"],
                units={normalize_unit_key(u): (float(f[0]), float(f[1])) for u, f in a["units"].items()},
                plausible=(float(a["plausible"][0]), float(a["plausible"][1])),
                display_decimals=int(a["display_decimals"]),
                unconvertible={
                    normalize_unit_key(u): (float(r[0]), float(r[1]))
                    for u, r in (a.get("unconvertible") or {}).items()
                },
                critical_low=crit.get("low"),
                critical_high=crit.get("high"),
                decimals={normalize_unit_key(u): int(d) for u, d in (a.get("decimals") or {}).items()},
            )
            self.analytes[key] = analyte
            for name in (*analyte.synonyms, *analyte.synonyms_en, analyte.name, key):
                self._by_name.setdefault(fold(name), key)

    # -- names ---------------------------------------------------------------

    def match(self, raw_name: str) -> str | None:
        """Return the analyte key for a name from a document, or None if it is not in the dictionary.

        Tries the whole name, then the text inside and outside parentheses, e.g.
        "Tyreotropina (TSH)" -> "tyreotropina tsh", "tsh", "tyreotropina".
        """
        candidates = [raw_name]
        inner = re.findall(r"\(([^)]*)\)", raw_name)
        outer = re.sub(r"\([^)]*\)", " ", raw_name)
        candidates += inner + [outer]
        for cand in candidates:
            key = self._by_name.get(fold(cand))
            if key:
                return key
        return None

    # -- units ---------------------------------------------------------------

    def unit_key(self, unit_raw: str | None) -> str | None:
        if not unit_raw:
            return None
        u = normalize_unit_key(unit_raw)
        u = re.sub(r"/i$", "/l", u)  # OCR reads "l" as "I": "mIU/I", "U/I"
        u = self.unit_aliases.get(u, u)
        if u.startswith("u") and ("mol" in u or "iu" in u):
            u = "µ" + u[1:]
        return u

    def to_canonical(self, key: str, value: float, unit_raw: str | None) -> tuple[float | None, str | None]:
        """Convert a value to the analyte's canonical unit.

        Returns (canonical value, unit label). The value is None when the unit is unknown for the
        analyte. For valid units that must not be converted (prolactin in mIU/l), the value stays
        in its own unit and the unit label says which one.
        """
        analyte = self.analytes[key]
        u = self.unit_key(unit_raw)
        if u is None:
            return None, None
        if u in analyte.units:
            a, b = analyte.units[u]
            return a * value + b, analyte.unit
        if u in analyte.unconvertible:
            return value, unit_raw.strip() if unit_raw else u
        return None, None

    def is_convertible(self, key: str, unit_raw: str | None) -> bool:
        u = self.unit_key(unit_raw)
        return u is not None and u in self.analytes[key].units

    def is_known_unit(self, key: str, unit_raw: str | None) -> bool:
        u = self.unit_key(unit_raw)
        a = self.analytes[key]
        return u is not None and (u in a.units or u in a.unconvertible)

    def plausible_range(self, key: str, unit_raw: str | None) -> tuple[float, float] | None:
        """Plausibility range in the unit that to_canonical() returns for this unit."""
        a = self.analytes[key]
        u = self.unit_key(unit_raw)
        if u in a.unconvertible:
            return a.unconvertible[u]
        if u in a.units:
            return a.plausible
        return None


@lru_cache(maxsize=4)
def load_dictionary(path: Path = DEFAULT_DICTIONARY) -> Dictionary:
    with open(path, encoding="utf-8") as f:
        return Dictionary(yaml.safe_load(f))


NUMBER_RE = re.compile(r"^\s*([<>≤≥]=?)?\s*([+-]?\d[\d\s.,]*)\s*$")


def parse_number(raw: str) -> tuple[float | None, str | None]:
    """Parse a value as written in a Polish or English lab report.

    Returns (value, qualifier). Accepts a decimal comma or dot; "<0,1" -> (0.1, "<").
    A single separator followed by exactly three digits ("1.250") is read as a decimal separator;
    the caller flags such values as AMBIGUOUS_DECIMAL when both readings are plausible.
    """
    m = NUMBER_RE.match(raw or "")
    if not m:
        return None, None
    qual = m.group(1)
    qualifier = None
    if qual:
        qualifier = "<" if qual[0] in "<≤" else ">"
    digits = m.group(2).replace(" ", "")
    seps = [c for c in digits if c in ".,"]
    if len(seps) > 1:
        # "1.234,5" or "1,234.5": the last separator is the decimal one.
        last = max(digits.rfind("."), digits.rfind(","))
        digits = re.sub(r"[.,]", "", digits[:last]) + "." + digits[last + 1 :]
    else:
        digits = digits.replace(",", ".")
    try:
        return float(digits), qualifier
    except ValueError:
        return None, None


def alternative_reading(raw: str) -> float | None:
    """For "1.250" / "1,250" return the thousands-separator reading (1250), else None."""
    m = NUMBER_RE.match(raw or "")
    if not m:
        return None
    digits = m.group(2).replace(" ", "")
    if re.fullmatch(r"[+-]?\d{1,3}[.,]\d{3}", digits):
        return float(re.sub(r"[.,]", "", digits))
    return None
