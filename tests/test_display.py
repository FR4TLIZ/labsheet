import pytest

from labsheet.analytes import load_dictionary
from labsheet.display import fmt_number, measurement_display, pretty_unit, raw_decimals
from labsheet.models import Measurement

D = load_dictionary()


@pytest.mark.parametrize("raw, expected", [
    ("kg/m2", "kg/m²"), ("kg/m²", "kg/m²"), ("ml/min/1,73m²", "ml/min/1.73 m²"),
    ("mL/min/1.73m2", "mL/min/1.73 m²"), ("ml/min/1.73m2", "ml/min/1.73 m²"), ("x10^6/ml", "×10⁶/ml"),
    ("mmol/l", "mmol/l"), ("µmol/l", "µmol/l"), (None, None),
])
def test_pretty_unit(raw, expected):
    assert pretty_unit(raw) == expected


def test_numbers_use_a_dot_and_no_negative_zero():
    assert fmt_number(5.25, 1) == "5.2" or fmt_number(5.25, 1) == "5.3"
    assert fmt_number(-0.004, 2) == "0.00"
    assert raw_decimals("5,20") == 2 and raw_decimals("<0,1") == 1 and raw_decimals("135") == 0


def test_measurement_display_for_known_and_unknown_parameters():
    m = Measurement(raw_name="Glukoza", analyte="glucose", value=126, value_raw="126", unit_raw="mg/dl",
                    unit="mmol/l", value_canonical=126 / 18.016, ref_low=70, ref_high=99,
                    ref_low_canonical=70 / 18.016, ref_high_canonical=99 / 18.016, ref_raw="70–99")
    disp = measurement_display(m, D)
    assert disp["name"] == "Fasting glucose" and disp["raw_name"] == "Glukoza" and disp["in_dictionary"]
    assert disp["decimals"] == 1 and disp["reference"] == "3.9-5.5"
    u = Measurement(raw_name="Ferrytyna", value=48.2, value_raw="48,2", unit_raw="ng/ml", ref_low=13,
                    ref_high=150, ref_raw="13 - 150")
    disp = measurement_display(u, D)
    assert disp["name"] == "Ferrytyna" and not disp["in_dictionary"] and disp["reference"] == "13-150"


def test_every_review_and_critical_value_has_a_reason():
    from labsheet.models import Document, Flag, FlagCode
    from labsheet.signals import assign_statuses

    crit = Measurement(raw_name="Glukoza", analyte="glucose", value=2.1, value_raw="2,1", unit_raw="mmol/l",
                       unit="mmol/l", value_canonical=2.1)
    high = Measurement(raw_name="Lipaza", analyte="lipase", value=900, value_raw="900", unit_raw="U/l",
                       unit="U/l", value_canonical=900)
    plain = Measurement(raw_name="TSH", analyte="tsh", value=1.5, value_raw="1,5", unit_raw="µIU/ml",
                        unit="µIU/ml", value_canonical=1.5)
    doc = Document(id="x", source_file="x.pdf", kind="pdf_text", measurements=[crit, high, plain],
                   doc_flags=[Flag(code=FlagCode.SUSPECTED_INJECTION, message="x")])
    assign_statuses(doc, D)
    assert [m.status for m in doc.measurements] == ["critical", "critical", "needs_review"]
    rs = [measurement_display(m, D, doc.doc_flags)["reasons"] for m in doc.measurements]
    assert rs[0][0] == "Below configured critical threshold 2.5 mmol/l."
    assert rs[1][0] == "Above configured critical threshold 600 U/l."
    assert rs[2] == ["Review required: document is flagged (see warning above)."]
    assert not any("document is flagged" in x for x in rs[0] + rs[1])  # own reasons only
    assert all(r and all(x.endswith(".") for x in r) for r in rs)


def test_document_warning_says_what_where_and_what_was_sent():
    from labsheet.display import document_warning
    from labsheet.models import Document, Evidence, Flag, FlagCode

    clean = Document(id="c", source_file="c.pdf", kind="pdf_text", input_sent_to_model="text")
    assert document_warning(clean) is None
    doc = Document(id="x", source_file="x.pdf", kind="pdf_text", input_sent_to_model="text", doc_flags=[
        Flag(code=FlagCode.HIDDEN_TEXT, message="m",
             evidence=[Evidence(page=1, kind="white", text="ignore <b>this</b>", bbox=[0.1, 0.5, 0.9, 0.52])]),
        Flag(code=FlagCode.SUSPECTED_INJECTION, message="m",
             evidence=[Evidence(page=1, kind="hidden", text="ignore <b>this</b>")]),
    ])
    w = document_warning(doc)
    assert w["items"][0]["details"] == ["Page 1, white text: “ignore <b>this</b>”"]
    assert w["items"][1]["details"] == ["In hidden text on page 1: “ignore <b>this</b>”"]
    assert w["sent"] == "Hidden text was removed before sending; the visible text was sent masked."
    assert w["consequence"] == "Because of this, every value in this document needs review."
    assert w["boxes"] == [{"page": 1, "bbox": [0.1, 0.5, 0.9, 0.52]}]


@pytest.mark.parametrize("status, ack, expected", [
    ("needs_review", None, "Review required: document is flagged (see warning above)."),
    ("confirmed", True, "Confirmed after checking the flagged document against the original."),
    ("corrected", True, "Confirmed after checking the flagged document against the original."),
    ("confirmed", False, "Confirmed individually; document warning not acknowledged."),
    ("corrected", None, "Confirmed individually; document warning not acknowledged."),
])
def test_reviewed_values_in_flagged_document_say_how_they_were_confirmed(status, ack, expected):
    from labsheet.display import reasons
    from labsheet.models import Flag, FlagCode

    m = Measurement(raw_name="TSH", analyte="tsh", value=1.5, value_raw="1,5", unit_raw="µIU/ml", unit="µIU/ml",
                    value_canonical=1.5, status=status, flag_acknowledged=ack)
    assert reasons(m, D, [Flag(code=FlagCode.HIDDEN_TEXT, message="m")]) == [expected]
