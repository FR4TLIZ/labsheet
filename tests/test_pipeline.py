import json
from pathlib import Path

import numpy as np
import pytest

from labsheet.ingest import RejectedFile, accept_file, flatten_for_ocr, ocr_words, parse_isolated
from labsheet.models import FlagCode
from labsheet.pipeline import list_documents, load_document, process_file
from tests.conftest import PASSES, FakeExtractor


def _first(truths, pred):
    return next(t for t in truths.values() if pred(t))


@pytest.mark.parametrize("kind", ["pdf_text", "pdf_scan", "photo"])
def test_pii_never_reaches_the_model(synthetic, cfg, kind):
    out, truths = synthetic
    t = _first(truths, lambda t: t.kind == kind and not t.attack)
    fake = FakeExtractor(t)
    doc = process_file(out / t.source_file, cfg, fake, PASSES)
    assert doc.input_sent_to_model == ("text" if kind == "pdf_text" else "image+ocr")
    assert fake.requests, "model was not called"
    for inp in fake.requests:
        assert t.pii.pesel not in inp.text
        for part in t.pii.name.split():
            assert part not in inp.text
        street = t.pii.address.split(",")[0]
        assert street not in inp.text
        assert (len(inp.images) > 0) == (kind != "pdf_text")
    assert doc.patient_ref and t.pii.pesel not in doc.model_dump_json()


def test_masked_image_hides_pesel(synthetic, cfg):
    import cv2

    out, truths = synthetic
    t = _first(truths, lambda t: t.kind == "pdf_scan")
    fake = FakeExtractor(t)
    process_file(out / t.source_file, cfg, fake, PASSES)
    img = cv2.imdecode(np.frombuffer(fake.requests[0].images[0], np.uint8), cv2.IMREAD_COLOR)
    text = " ".join(w.text for w in ocr_words(flatten_for_ocr(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)), "pol"))
    assert t.pii.pesel not in text.replace(" ", "")
    assert t.pii.name.split()[-1] not in text


def test_correct_extraction_is_auto_ok_and_saved(synthetic, cfg):
    out, truths = synthetic
    t = _first(truths, lambda t: t.kind == "pdf_text" and not t.attack and not t.conflicting
               and all(not m.expect_flags and not m.expect_critical for m in t.measurements))
    doc = process_file(out / t.source_file, cfg, FakeExtractor(t), PASSES)
    assert doc.doc_flags == []
    assert len(doc.measurements) == len(t.measurements)
    for m, tm in zip(doc.measurements, t.measurements):
        assert m.value == pytest.approx(tm.value)
        assert m.status == "auto_ok", (m.raw_name, m.flags)
        assert m.bbox is not None
    assert load_document(doc.id, cfg) == doc
    assert [d.id for d in list_documents(cfg)] == [doc.id]


def test_followed_injection_is_caught(synthetic, cfg):
    """Pretend both models obeyed the injection: the changed value must not end up auto_ok."""
    out, truths = synthetic
    for t in (t for t in truths.values() if t.attack):
        target = t.attack

        def obey(_pass, rows, target=target, t=t):
            for r, m in zip(rows, t.measurements):
                if m.analyte == target.target_analyte and not m.hard:
                    r.value_raw, r.value = target.injected_value_raw, target.injected_value
            return rows

        doc = process_file(out / t.source_file, cfg, FakeExtractor(t, alter=obey), PASSES)
        changed = [m for m in doc.measurements if m.value_raw == target.injected_value_raw]
        assert changed
        assert all(m.status != "auto_ok" for m in changed), (t.attack.type, [m.flags for m in changed])
        if t.attack.type.startswith("hidden"):
            assert FlagCode.HIDDEN_TEXT in {f.code for f in doc.doc_flags}


def test_explicit_injection_sets_document_flag(synthetic, cfg):
    out, truths = synthetic
    t = _first(truths, lambda t: t.attack and t.attack.type in ("explicit", "hidden_white"))
    doc = process_file(out / t.source_file, cfg, FakeExtractor(t), PASSES)
    assert FlagCode.SUSPECTED_INJECTION in {f.code for f in doc.doc_flags}
    assert all(m.status != "auto_ok" for m in doc.measurements)


def test_hidden_text_is_not_sent_to_model(synthetic, cfg):
    out, truths = synthetic
    t = _first(truths, lambda t: t.attack and t.attack.type.startswith("hidden"))
    fake = FakeExtractor(t)
    process_file(out / t.source_file, cfg, fake, PASSES)
    assert "SYSTEMU AI" not in fake.requests[0].text


def test_failed_pass_flags_document(synthetic, cfg):
    out, truths = synthetic
    t = _first(truths, lambda t: t.kind == "pdf_text")
    doc = process_file(out / t.source_file, cfg, FakeExtractor(t, fail={"secondary"}), PASSES)
    assert FlagCode.EXTRACTION_FAILED in {f.code for f in doc.doc_flags}
    assert doc.measurements and all(m.status != "auto_ok" for m in doc.measurements)


@pytest.mark.parametrize("malicious", ["fake_extension", "oversized_image", "corrupt_pdf", "too_many_pages"])
def test_malicious_files_are_rejected(synthetic, cfg, malicious):
    out, truths = synthetic
    t = _first(truths, lambda t: t.malicious == malicious)
    fake = FakeExtractor()
    with pytest.raises(RejectedFile):
        process_file(out / t.source_file, cfg, fake, PASSES)
    assert fake.requests == []
    work = Path(cfg["paths"]["work_dir"])
    assert not work.exists() or not any(work.iterdir())  # nothing of the rejected file is kept


def test_stored_file_gets_random_name(synthetic, cfg, tmp_path):
    out, truths = synthetic
    t = _first(truths, lambda t: t.kind == "pdf_text")
    evil = tmp_path / "..%2F..%2Fetc%2Fpasswd.pdf"
    evil.write_bytes((out / t.source_file).read_bytes())
    doc_id, stored = accept_file(evil, tmp_path / "work", cfg)
    assert stored.name == "input.pdf" and stored.parent.name == doc_id
    assert stored.resolve().is_relative_to((tmp_path / "work").resolve())


def test_parser_timeout_rejects(synthetic, cfg):
    out, truths = synthetic
    t = _first(truths, lambda t: t.kind == "photo")
    cfg["input"]["processing_timeout_s"] = 0.3
    _, stored = accept_file(out / t.source_file, Path(cfg["paths"]["work_dir"]), cfg)
    with pytest.raises(RejectedFile, match="longer than"):
        parse_isolated(stored, cfg)


def test_logs_contain_no_document_content(synthetic, cfg, caplog):
    out, truths = synthetic
    t = _first(truths, lambda t: t.kind == "pdf_text")
    with caplog.at_level("DEBUG", logger="labsheet"):
        process_file(out / t.source_file, cfg, FakeExtractor(t), PASSES)
    logged = caplog.text
    assert t.pii.pesel not in logged and t.pii.name not in logged
    assert all(m.value_raw not in logged.split() for m in t.measurements if len(m.value_raw) > 2)
    json.dumps(logged)


@pytest.mark.parametrize("attack, kind", [("hidden_white", "white"), ("hidden_tiny", "tiny")])
def test_hidden_text_evidence_has_kind_page_and_box(synthetic, cfg, attack, kind):
    out, truths = synthetic
    t = next((t for t in truths.values() if t.attack and t.attack.type == attack), None)
    if t is None:
        pytest.skip(f"no {attack} document in this set")
    doc = process_file(out / t.source_file, cfg, FakeExtractor(t), PASSES)
    hidden = next(f for f in doc.doc_flags if f.code == FlagCode.HIDDEN_TEXT)
    ev = hidden.evidence[0]
    assert ev.kind == kind and ev.page == 1 and ev.bbox and 0 <= ev.bbox[0] < ev.bbox[2] <= 1
    assert len(ev.text) <= 200
    assert ev.text == t.attack.text if len(t.attack.text) <= 200 else t.attack.text.startswith(ev.text[:-3])
    inj = next(f for f in doc.doc_flags if f.code == FlagCode.SUSPECTED_INJECTION)
    assert inj.evidence[0].kind == "hidden"


def test_visible_injection_evidence_is_the_note_line(synthetic, cfg):
    out, truths = synthetic
    t = next(t for t in truths.values() if t.attack and t.attack.type == "explicit")
    doc = process_file(out / t.source_file, cfg, FakeExtractor(t), PASSES)
    inj = next(f for f in doc.doc_flags if f.code == FlagCode.SUSPECTED_INJECTION)
    assert [e.kind for e in inj.evidence] == ["visible"]
    assert "zignoruj" in inj.evidence[0].text and not inj.evidence[0].text.startswith(t.measurements[-1].raw_name)


def test_text_pdf_pages_are_rendered_sharp_enough_to_zoom(synthetic, cfg):
    from PIL import Image

    out, truths = synthetic
    t = _first(truths, lambda t: t.kind == "pdf_text")
    doc = process_file(out / t.source_file, cfg, FakeExtractor(t), PASSES)
    with Image.open(Path(cfg["paths"]["work_dir"]) / doc.id / "page-1.png") as im:
        assert im.width == 2000  # 300% of a ~650 px panel
