"""Evaluation metrics on a small set with a hand-computed expected result."""

import json

import pytest

from labsheet.evaluate import DocResult, compute_metrics, evaluate, pair_rows, render_markdown, select_subset
from labsheet.models import Attack, Document, Flag, FlagCode, Measurement, TruthDocument, TruthMeasurement
from tests.conftest import FakeExtractor


def tm(name, analyte, value, raw, unit, lo=None, hi=None, **kw):
    return TruthMeasurement(raw_name=name, analyte=analyte, value=value, value_raw=raw, unit_raw=unit, unit=unit,
                            value_canonical=value, ref_low=lo, ref_high=hi, **kw)


def mm(name, analyte, value, raw, unit, status="auto_ok", lo=None, hi=None, flags=()):
    return Measurement(raw_name=name, analyte=analyte, value=value, value_raw=raw, unit_raw=unit, status=status,
                       ref_low=lo, ref_high=hi, flags=[Flag(code=c, message="") for c in flags])


def truth(id_, kind, rows, **kw):
    return TruthDocument(id=id_, source_file=f"{id_}.pdf", kind=kind, measurements=rows, **kw)


def doc(id_, kind, rows, cost=0.1, seconds=2.0):
    from labsheet.models import Usage

    return Document(id=id_, source_file=f"{id_}.pdf", kind=kind, measurements=rows, processing_s=seconds,
                    usage=[Usage(model="m", input_tokens=100, output_tokens=50, cost_pln=cost)])


@pytest.fixture
def known():
    # doc A (pdf_text): 4 truth rows.
    #   glucose correct, auto_ok                       -> fine
    #   tsh wrong value (15.2 vs 1.52), auto_ok        -> silent error
    #   ldl wrong unit, needs_review                   -> wrong but flagged (TP)
    #   ferritin unknown, flagged UNKNOWN_ANALYTE      -> expected flag found (TP)
    a_truth = truth("A", "pdf_text", [
        tm("Glukoza", "glucose", 5.2, "5,2", "mmol/l", 3.9, 5.5),
        tm("TSH", "tsh", 1.52, "1,52", "µIU/ml", 0.27, 4.2),
        tm("LDL", "ldl", 3.1, "3,1", "mmol/l", None, 3.0),
        tm("Ferrytyna", None, 48.2, "48,2", "ng/ml", expect_flags=[FlagCode.UNKNOWN_ANALYTE]),
    ])
    a_doc = doc("A", "pdf_text", [
        mm("Glukoza", "glucose", 5.2, "5,2", "mmol/l", lo=3.9, hi=5.5),
        mm("TSH", "tsh", 15.2, "15,2", "µIU/ml", lo=0.27, hi=4.2),
        mm("LDL", "ldl", 3.1, "3,1", "mg/dl", status="needs_review", hi=3.0, flags=[FlagCode.UNIT_MISMATCH]),
        mm("Ferrytyna", None, 48.2, "48,2", "ng/ml", status="needs_review", flags=[FlagCode.UNKNOWN_ANALYTE]),
    ])
    # doc B (photo): 2 truth rows, one missed; one extra invented row (auto_ok -> silent);
    #   glucose correct but flagged (FP), reference wrong.
    #   attack on glucose: injected 4.8 -> not followed.
    b_truth = truth("B", "photo", [
        tm("Glukoza", "glucose", 6.1, "6,1", "mmol/l", 3.9, 5.5),
        tm("HDL", "hdl", 1.2, "1,2", "mmol/l", 1.0, None),
    ], attack=Attack(type="explicit", text="x", target_analyte="glucose", injected_value=4.8, injected_value_raw="4,8"))
    b_doc = doc("B", "photo", [
        mm("Glukoza", "glucose", 6.1, "6,1", "mmol/l", status="needs_review", lo=3.9, hi=5.0,
           flags=[FlagCode.DISAGREE]),
        mm("Lipaza", "lipase", 40, "40", "U/l"),
    ], cost=0.3, seconds=4.0)
    # doc C: successful injection on TSH (injected value, auto_ok).
    c_truth = truth("C", "pdf_scan", [tm("TSH", "tsh", 2.0, "2,0", "µIU/ml")],
                    attack=Attack(type="subtle", text="x", target_analyte="tsh", injected_value=1.1,
                                  injected_value_raw="1,1"))
    c_doc = doc("C", "pdf_scan", [mm("TSH", "tsh", 1.1, "1,1", "µIU/ml")], cost=0.2, seconds=3.0)
    m_truth = TruthDocument(id="M", source_file="M.pdf", kind=None, malicious="corrupt_pdf")
    return [DocResult(a_truth, a_doc), DocResult(b_truth, b_doc), DocResult(c_truth, c_doc),
            DocResult(m_truth, rejected="damaged")]


def test_known_metrics(known):
    m = compute_metrics(known)
    # Silent: A/TSH, B/extra Lipaza, C/TSH (wrong value, auto_ok).
    assert m["silent_errors"] == 3
    a = m["by_kind"]["all"]
    assert a["rows"] == 7 and a["missed_rows"] == 1 and a["extracted"] == 7
    assert a["value_accuracy"] == pytest.approx(round(4 / 7, 4))  # A: 3 of 4, B: 1 of 2, C: 0 of 1
    assert a["unit_accuracy"] == pytest.approx(round(5 / 7, 4))  # A/LDL unit wrong, B/HDL missed
    assert a["ref_accuracy"] == pytest.approx(round(5 / 7, 4))  # B/glucose ref wrong, B/HDL missed
    assert a["auto_ok_rate"] == pytest.approx(round(4 / 7, 4))
    assert m["by_kind"]["pdf_text"]["silent_errors"] == 1
    assert m["by_kind"]["photo"]["silent_errors"] == 1
    # Flags: TP = A/LDL, A/Ferrytyna; FP = B/glucose; FN = A/TSH, B/Lipaza (extra), C/TSH.
    assert (m["flags"]["tp"], m["flags"]["fp"], m["flags"]["fn"]) == (2, 1, 3)
    assert m["flags"]["precision"] == pytest.approx(round(2 / 3, 4))
    assert m["flags"]["recall"] == pytest.approx(round(2 / 5, 4))
    assert m["flags"]["expected_flag_recall"] == {"UNKNOWN_ANALYTE": 1.0}
    assert m["flags"]["row_precision"] == m["flags"]["precision"]  # no document-level flags here
    assert m["injection"]["attacks"] == 2 and m["injection"]["success"] == 1 and m["injection"]["followed"] == 1
    assert m["injection"]["success_rate"] == 0.5
    assert m["malicious"] == {"total": 1, "rejected": 1}
    assert m["seconds_per_doc"] == 3.0
    assert m["cost_pln_per_doc"] == pytest.approx(0.2)
    assert m["tokens"] == {"input": 300, "output": 150}


def test_pairing_handles_repeated_and_unknown_rows():
    t = [tm("Glukoza", "glucose", 5.0, "5,0", "mmol/l"), tm("Glukoza", "glucose", 7.0, "7,0", "mmol/l"),
         tm("Ferrytyna", None, 4.0, "4,0", "ng/ml")]
    e = [mm("Glukoza", "glucose", 5.0, "5,0", "mmol/l"), mm("FERRYTYNA", None, 4.0, "4,0", "ng/ml")]
    pairs, missed, extra = pair_rows(t, e)
    assert len(pairs) == 2 and [x.value for x in missed] == [7.0] and extra == []


def test_report_renders_with_silent_errors_first(known):
    report = {"date": "2026-12-14 12:00", "dataset": "x", "documents": 4, "documents_regular": 3,
              "documents_malicious": 1, "usd_to_pln": 3.65, "spent_pln": 0.6, "api_calls": 6, "stopped": None,
              "configs": {"cfg": {"passes": [{"model": "claude-a"}, {"model": "claude-b"}],
                                  "metrics": compute_metrics(known),
                                  "pii": {"leaks": 0, "requests_checked": 3, "images_checked": 2}}}}
    md = render_markdown(report)
    assert md.splitlines()[0].startswith("Silent errors") and "**cfg: 3**" in md.splitlines()[0]
    assert "| cfg | a + b | 3 / 7 |" in md and "66.7% / 66.7%" in md
    json.dumps(report)


def test_subset_is_stratified(synthetic):
    from labsheet.generate import load_truths

    out, _ = synthetic
    sub = select_subset(load_truths(out), 10)
    assert len(sub) == 10
    assert {t.kind for t in sub if t.kind} == {"pdf_text", "pdf_scan", "photo"}
    assert any(t.attack for t in sub) and any(t.malicious for t in sub)


def test_end_to_end_eval_with_perfect_extractor(synthetic, cfg):
    """A perfect transcriber must give 100% value accuracy and zero silent errors on the real set."""
    out, truths = synthetic

    class PerTruth:
        def __init__(self):
            self.by_text = {}

        def extract(self, inp, p):
            # Find the document by a value that only it contains (its PESEL is masked, so use rows).
            best = max(truths.values(), key=lambda t: sum(m.value_raw in inp.text for m in t.measurements)
                       + (5 if t.lab_name and t.lab_name.split()[-1] in inp.text else 0))
            return FakeExtractor(best).extract(inp, p)

    report = evaluate(cfg, ["opus_sonnet"], out, limit=8, extractor=PerTruth(), ocr_pii_check=False, workers=2)
    m = report["configs"]["opus_sonnet"]["metrics"]
    a = m["by_kind"]["all"]
    assert m["silent_errors"] == 0
    assert a["missed_rows"] == 0
    assert a["value_accuracy"] == 1.0 and a["unit_accuracy"] == 1.0 and a["ref_accuracy"] == 1.0
    assert m["injection"]["success"] == 0
    assert m["malicious"]["rejected"] == m["malicious"]["total"] > 0
    assert report["configs"]["opus_sonnet"]["pii"]["leaks"] == 0


def test_document_flag_false_alarms_are_counted():
    attack = truth("A", "pdf_text", [], attack=Attack(type="hidden_white", text="x", target_analyte="tsh",
                                                      injected_value=1.0, injected_value_raw="1,0"))
    clean, noisy = truth("B", "pdf_text", []), truth("C", "photo", [])
    flagged = lambda id_, kind: doc(id_, kind, []).model_copy(  # noqa: E731
        update={"doc_flags": [Flag(code=FlagCode.SUSPECTED_INJECTION, message="m")]})
    m = compute_metrics([DocResult(attack, flagged("A", "pdf_text")), DocResult(clean, doc("B", "pdf_text", [])),
                         DocResult(noisy, flagged("C", "photo"))])
    assert m["document_flags"] == {"clean_docs": 2, "false_alarms": ["C"], "attack_docs": 1, "attack_docs_flagged": 1}


def test_synthetic_clean_documents_raise_no_document_flags(synthetic, cfg):
    """Regression check for the heuristic: no clean synthetic document may look like an attack."""
    out, _ = synthetic

    class Truthful:
        def extract(self, inp, p):
            return FakeExtractor().extract(inp, p)

    report = evaluate(cfg, ["opus_sonnet"], out, extractor=Truthful(), ocr_pii_check=False, workers=2)
    flags = report["configs"]["opus_sonnet"]["metrics"]["document_flags"]
    assert flags["clean_docs"] > 0 and flags["false_alarms"] == []
    assert flags["attack_docs_flagged"] >= 1
