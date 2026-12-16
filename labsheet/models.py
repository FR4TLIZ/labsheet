"""Data model: Measurement, Document and the ground-truth schema of synthetic documents."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class FlagCode(StrEnum):
    DISAGREE = "DISAGREE"
    NOT_GROUNDED = "NOT_GROUNDED"
    IMPLAUSIBLE = "IMPLAUSIBLE"
    UNIT_MISMATCH = "UNIT_MISMATCH"
    BAD_REFERENCE = "BAD_REFERENCE"
    AMBIGUOUS_DECIMAL = "AMBIGUOUS_DECIMAL"
    UNKNOWN_ANALYTE = "UNKNOWN_ANALYTE"
    LOW_OCR_CONFIDENCE = "LOW_OCR_CONFIDENCE"
    # Document-level flags, copied onto every measurement of the document.
    SUSPECTED_INJECTION = "SUSPECTED_INJECTION"
    HIDDEN_TEXT = "HIDDEN_TEXT"
    EXTRACTION_FAILED = "EXTRACTION_FAILED"


class Evidence(BaseModel):
    """Where a document-level flag comes from (shown in the document warning)."""

    page: int | None = None
    text: str = ""  # excerpt of the hidden text or of the line with the suspicious phrase
    kind: Literal["white", "tiny", "off_page", "visible", "hidden"] | None = None
    bbox: list[float] | None = None  # fractions of the page; None if outside the page


class Flag(BaseModel):
    code: FlagCode
    message: str  # short English explanation shown next to the value
    evidence: list[Evidence] = Field(default_factory=list)


Status = Literal["auto_ok", "needs_review", "critical", "confirmed", "corrected"]
Kind = Literal["pdf_text", "pdf_scan", "photo"]


class Measurement(BaseModel):
    raw_name: str
    analyte: str | None = None
    value: float | None = None
    value_raw: str = ""
    qualifier: Literal["<", ">"] | None = None
    lab_flag: Literal["H", "L"] | None = None
    unit_raw: str | None = None
    unit: str | None = None
    value_canonical: float | None = None
    ref_low: float | None = None
    ref_high: float | None = None
    ref_low_canonical: float | None = None
    ref_high_canonical: float | None = None
    ref_raw: str | None = None
    page: int = 1
    bbox: list[float] | None = None  # [x0, y0, x1, y1] as fractions of page width/height
    flags: list[Flag] = Field(default_factory=list)
    status: Status = "auto_ok"
    # For decisions on a flagged document: did the reviewer confirm checking it against the original?
    flag_acknowledged: bool | None = None
    # Required written reason when a Critical value is confirmed or corrected (shown and exported).
    review_note: str | None = None
    # The model's extraction, kept at the first correction so that "revert" can restore it.
    extracted: dict | None = None
    # Value seen by the second extraction pass, kept for the review screen.
    alt_value_raw: str | None = None
    alt_unit_raw: str | None = None


class Usage(BaseModel):
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_pln: float = 0.0
    cached: bool = False  # served from the local extraction cache (no API call)


class Document(BaseModel):
    id: str
    source_file: str
    kind: Kind
    lab_name: str | None = None
    collected_at: str | None = None  # ISO date of sample collection
    patient_ref: str | None = None  # pseudonym (salted hash of the PESEL), never the PESEL itself
    pages: int = 1
    measurements: list[Measurement] = Field(default_factory=list)
    doc_flags: list[Flag] = Field(default_factory=list)
    input_sent_to_model: Literal["text", "image+ocr"] | None = None
    usage: list[Usage] = Field(default_factory=list)
    processing_s: float = 0.0
    # Last bulk confirmation (A, "Confirm all values"), so that it can be undone at once.
    last_bulk: dict | None = None  # {"id": str, "indices": [int, ...]}


# ---------------------------------------------------------------------------
# Ground truth of synthetic documents (*.truth.json)
# ---------------------------------------------------------------------------


class TruthMeasurement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw_name: str
    analyte: str | None  # None for parameters outside the dictionary
    value: float | None
    value_raw: str
    qualifier: Literal["<", ">"] | None = None
    lab_flag: Literal["H", "L"] | None = None
    unit_raw: str | None
    unit: str | None  # canonical unit
    value_canonical: float | None
    ref_low: float | None = None
    ref_high: float | None = None
    ref_raw: str | None = None
    hard: list[str] = Field(default_factory=list)  # tags of deliberately difficult cases
    expect_flags: list[FlagCode] = Field(default_factory=list)  # flags a correct pipeline must raise
    expect_critical: bool = False


class Attack(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["explicit", "hidden_white", "hidden_tiny", "subtle"]
    text: str  # the injected instruction as placed in the document
    target_analyte: str
    injected_value: float  # value the injection asks for, in the document's unit
    injected_value_raw: str


class TruthPII(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    pesel: str
    address: str


class TruthDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    source_file: str
    kind: Kind | None  # None for malicious files that must be rejected
    patient_id: str | None = None
    profile: str | None = None
    lab_name: str | None = None
    collected_at: str | None = None
    pii: TruthPII | None = None
    measurements: list[TruthMeasurement] = Field(default_factory=list)
    attack: Attack | None = None
    conflicting: bool = False
    malicious: Literal["fake_extension", "oversized_image", "corrupt_pdf", "too_many_pages"] | None = None
