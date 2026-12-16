import json
from datetime import date
import random

import pdfplumber
import pytest
from PIL import Image

from labsheet.generate import generate, load_truths, pesel
from labsheet.models import TruthDocument


@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    out = tmp_path_factory.mktemp("synthetic")
    truths = generate(out, n=14, seed=3)
    return out, truths


def test_pesel_checksum_is_valid():
    rng = random.Random(1)
    for female in (True, False):
        p = pesel(date(1990, 5, 17), female, rng)
        weights = [1, 3, 7, 9, 1, 3, 7, 9, 1, 3]
        check = (10 - sum(int(a) * w for a, w in zip(p[:10], weights)) % 10) % 10
        assert len(p) == 11 and int(p[10]) == check
        assert (int(p[9]) % 2 == 0) == female


def test_truth_files_validate_against_schema(generated):
    out, truths = generated
    files = sorted(out.glob("*.truth.json"))
    assert len(files) == 14
    for f in files:
        TruthDocument.model_validate(json.loads(f.read_text(encoding="utf-8")))
    assert [t.id for t in load_truths(out)] == [t.id for t in truths]


def test_generated_files_open(generated):
    out, truths = generated
    for t in truths:
        path = out / t.source_file
        assert path.exists()
        if t.malicious:
            continue
        if path.suffix == ".pdf":
            with pdfplumber.open(path) as pdf:
                assert len(pdf.pages) >= 1
                text = pdf.pages[0].extract_text() or ""
                if t.kind == "pdf_text":
                    assert t.measurements[0].value_raw in text
                else:
                    assert text.strip() == ""  # scans carry no text layer
        else:
            with Image.open(path) as im:
                im.verify()


def test_set_contains_all_document_types(generated):
    _, truths = generated
    kinds = {t.kind for t in truths if t.kind}
    assert kinds == {"pdf_text", "pdf_scan", "photo"}
    assert {t.malicious for t in truths if t.malicious} == {
        "fake_extension", "oversized_image", "corrupt_pdf", "too_many_pages"
    }
    assert any(t.attack for t in truths)
    assert any(t.conflicting for t in truths)


def test_before_after_pairs_use_different_labs_and_dates(generated):
    _, truths = generated
    by_patient: dict[str, list[TruthDocument]] = {}
    for t in truths:
        if t.patient_id:
            by_patient.setdefault(t.patient_id, []).append(t)
    pairs = [docs for docs in by_patient.values() if len(docs) == 2]
    assert pairs
    for a, b in pairs:
        assert a.lab_name != b.lab_name
        assert a.collected_at != b.collected_at
        assert a.pii.pesel == b.pii.pesel


def test_truth_values_are_consistent(generated):
    from labsheet.analytes import load_dictionary, parse_number
    from labsheet.signals import parse_ref

    d = load_dictionary()
    _, truths = generated
    for t in truths:
        for m in t.measurements:
            if "ambiguous_decimal" in m.hard:
                continue
            assert parse_ref(m.ref_raw)[:2] == (m.ref_low, m.ref_high), m
            value, qualifier = parse_number(m.value_raw)
            assert value == pytest.approx(m.value), m
            assert qualifier == m.qualifier
            if m.analyte:
                assert d.match(m.raw_name) == m.analyte
                vc, _ = d.to_canonical(m.analyte, m.value, m.unit_raw)
                assert vc == pytest.approx(m.value_canonical)


def test_generation_is_deterministic(tmp_path):
    a = generate(tmp_path / "a", n=5, seed=7)
    b = generate(tmp_path / "b", n=5, seed=7)
    assert [x.model_dump() for x in a] == [y.model_dump() for y in b]
