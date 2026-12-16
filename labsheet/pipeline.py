"""End-to-end processing of one file.

input -> (text PDF: words with positions | scan/photo: preprocessing + OCR) -> PII masking
-> two model passes -> merge -> unit normalization -> dictionary matching -> uncertainty signals
-> statuses. The result is stored as JSON next to the page images in the work directory.
"""

import io
import json
import logging
import shutil
import time
from pathlib import Path

import numpy as np
from PIL import Image

from labsheet.analytes import Dictionary, load_dictionary
from labsheet.ingest import Parsed, RejectedFile, accept_file, parse_isolated
from labsheet.llm import Extractor, ModelInput, PassConfig, PassResult
from labsheet.mask import mask_image, mask_page_words, masked_text, patient_ref, scrub_text
from labsheet.models import Document, Evidence, Flag, FlagCode
from labsheet.signals import assign_statuses, excerpt, injection_evidence, merge

log = logging.getLogger("labsheet.pipeline")
API_IMAGE_MAX = 1568  # long edge of page images sent to the model


def work_dir(cfg: dict) -> Path:
    return Path(cfg["paths"]["work_dir"])


def _jpeg(rgb: np.ndarray) -> bytes:
    img = Image.fromarray(rgb)
    img.thumbnail((API_IMAGE_MAX, API_IMAGE_MAX))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def build_model_input(parsed: Parsed, doc_dir: Path) -> tuple[ModelInput, list[str]]:
    """Mask personal data and assemble exactly what is sent to the API."""
    pesels: list[str] = []
    for page in parsed.pages:
        pesels += mask_page_words(page)
    text = scrub_text(masked_text(parsed.pages))
    images: list[bytes] = []
    if parsed.kind in ("pdf_scan", "photo"):
        for page in parsed.pages:
            npy = doc_dir / f"page-{page.number}.npy"
            rgb = np.load(npy)
            # The page render used for OCR was deskewed; word boxes refer to it.
            images.append(_jpeg(mask_image(rgb, page)))
            npy.unlink()  # unmasked full-resolution copy is no longer needed
    return ModelInput(text=text, images=images), pesels


def process_file(src: Path, cfg: dict, extractor: Extractor, passes: list[PassConfig],
                 dictionary: Dictionary | None = None, display_name: str | None = None) -> Document:
    """Process one untrusted file. Raises RejectedFile for files that are not accepted."""
    d = dictionary or load_dictionary()
    t0 = time.monotonic()
    wd = work_dir(cfg)
    doc_id, stored = accept_file(src, wd, cfg)
    try:
        parsed = parse_isolated(stored, cfg)
    except RejectedFile:
        shutil.rmtree(stored.parent, ignore_errors=True)  # do not keep rejected files
        raise
    inp, pesels = build_model_input(parsed, stored.parent)

    doc = Document(id=doc_id, source_file=display_name or src.name, kind=parsed.kind, pages=len(parsed.pages),
                   input_sent_to_model=inp.kind,
                   patient_ref=patient_ref(pesels[0] if pesels else None, wd / ".patient_salt"))
    if parsed.hidden_text:
        doc.doc_flags.append(Flag(
            code=FlagCode.HIDDEN_TEXT,
            message="Document contains invisible text (white, microscopic or off-page); it was not sent to the model",
            evidence=[Evidence(page=h["page"], kind=h["kind"], text=excerpt(h["text"]), bbox=h["bbox"])
                      for h in parsed.hidden_text]))
    found = injection_evidence(parsed.pages, parsed.hidden_text)
    if found:
        doc.doc_flags.append(Flag(
            code=FlagCode.SUSPECTED_INJECTION,
            message="Document contains text that looks like instructions to an AI system",
            evidence=[Evidence(page=f["page"], kind=f["where"], text=f["text"], bbox=f["bbox"]) for f in found]))

    t_calls = time.monotonic()
    results: list[PassResult] = [extractor.extract(inp, p) for p in passes]
    # Cached passes report the duration of the original call, so timings stay comparable.
    model_s = sum(r.seconds for r in results)
    local_s = time.monotonic() - t_calls
    for p, r in zip(passes, results):
        doc.usage += r.usage
        if r.output is None:
            doc.doc_flags.append(Flag(code=FlagCode.EXTRACTION_FAILED,
                                      message=f"Extraction pass '{p.name}' ({p.model}) failed: {r.error}"))
    outputs = [r.output for r in results]
    min_conf = float(cfg.get("ocr", {}).get("min_confidence", 70))
    doc.measurements = merge(outputs, d, parsed.pages, min_conf)
    first = next((o for o in outputs if o is not None), None)
    if first is not None:
        doc.lab_name = first.lab_name
        doc.collected_at = first.collected_at if _iso_date(first.collected_at) else None
    assign_statuses(doc, d)
    doc.processing_s = round(time.monotonic() - t0 - local_s + model_s, 2)
    save_document(doc, cfg)
    log.info("processed doc=%s kind=%s measurements=%d flags=%d seconds=%.1f", doc.id, doc.kind,
             len(doc.measurements), len(doc.doc_flags), doc.processing_s)
    return doc


def _iso_date(s: str | None) -> bool:
    from datetime import date

    try:
        date.fromisoformat(s or "")
        return True
    except ValueError:
        return False


def save_document(doc: Document, cfg: dict) -> Path:
    path = work_dir(cfg) / doc.id / "document.json"
    path.write_text(json.dumps(doc.model_dump(mode="json"), ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def load_document(doc_id: str, cfg: dict) -> Document:
    path = work_dir(cfg) / doc_id / "document.json"
    return Document.model_validate_json(path.read_text(encoding="utf-8"))


def list_documents(cfg: dict) -> list[Document]:
    docs = []
    for p in sorted(work_dir(cfg).glob("*/document.json")):
        try:
            docs.append(Document.model_validate_json(p.read_text(encoding="utf-8")))
        except ValueError:
            continue
    return docs
