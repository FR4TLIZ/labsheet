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
    assert rs[2] == ["Document flagged: suspected injection."]
    assert all(r and all(x.endswith(".") for x in r) for r in rs)
