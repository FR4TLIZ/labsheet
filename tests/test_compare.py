import csv
import io

import pytest
from openpyxl import load_workbook

from labsheet.analytes import load_dictionary
from labsheet.compare import compare, safe_cell, to_csv, to_xlsx
from labsheet.models import Document, Measurement

D = load_dictionary()


def meas(name, raw, unit, ref=(None, None), status="confirmed", qualifier=None):
    from labsheet.analytes import parse_number

    key = D.match(name)
    value = parse_number(raw)[0]
    m = Measurement(raw_name=name, analyte=key, value=value, value_raw=raw, unit_raw=unit, status=status,
                    qualifier=qualifier, ref_low=ref[0], ref_high=ref[1])
    if key and D.is_known_unit(key, unit):
        m.value_canonical, m.unit = D.to_canonical(key, value, unit)
        if ref[0] is not None:
            m.ref_low_canonical = D.to_canonical(key, ref[0], unit)[0]
        if ref[1] is not None:
            m.ref_high_canonical = D.to_canonical(key, ref[1], unit)[0]
    return m


def doc(id_, date, ms, patient="p1"):
    return Document(id=id_, source_file=f"{id_}.pdf", kind="pdf_text", collected_at=date, patient_ref=patient,
                    lab_name=f"Lab {id_}", measurements=ms)


def test_mg_dl_versus_mmol_l_gives_correct_change():
    before = doc("a", "2026-01-10", [meas("Glukoza", "126", "mg/dl", (70, 99))])
    after = doc("b", "2026-05-10", [meas("Glukoza", "5,5", "mmol/l", (3.9, 5.5))])
    r = compare(before, after)
    row = r["rows"][0]
    assert row["unit"] == "mmol/l"
    assert row["before"] == pytest.approx(126 / 18.016)
    assert row["change"] == pytest.approx(5.5 - 126 / 18.016, abs=1e-5)
    assert row["change_pct"] == pytest.approx((5.5 - 126 / 18.016) / (126 / 18.016) * 100, abs=0.01)
    assert row["direction"] == "down"
    assert row["before_in_range"] is False and row["after_in_range"] is True  # each lab's own range
    assert not r["export_blocked"]


def test_hba1c_percent_versus_mmol_mol():
    before = doc("a", "2026-01-10", [meas("HbA1c", "7,0", "%")])
    after = doc("b", "2026-05-10", [meas("HbA1c", "48", "mmol/mol")])
    row = compare(before, after)["rows"][0]
    assert row["change"] == pytest.approx(48 - (10.93 * 7.0 - 23.5), abs=1e-6)


def test_parameter_in_one_document_only_is_kept():
    before = doc("a", "2026-01-10", [meas("Glukoza", "5,0", "mmol/l"), meas("TSH", "1,2", "µIU/ml")])
    after = doc("b", "2026-05-10", [meas("Glukoza", "5,0", "mmol/l"), meas("LH", "4,0", "mIU/ml")])
    rows = {r["parameter"]: r for r in compare(before, after)["rows"]}
    assert rows["TSH"]["note"] == "Missing in the after test." and rows["TSH"]["after"] is None
    assert rows["LH"]["note"] == "Missing in the before test."
    assert rows["Fasting glucose"]["direction"] == "same"


def test_prolactin_units_are_not_converted():
    before = doc("a", "2026-01-10", [meas("Prolaktyna", "12,0", "ng/ml")])
    after = doc("b", "2026-05-10", [meas("Prolaktyna", "250", "mIU/l")])
    row = compare(before, after)["rows"][0]
    assert row["change"] is None and "Units differ" in row["note"]


def test_export_blocked_until_reviewed_and_for_other_patient():
    before = doc("a", "2026-01-10", [meas("Glukoza", "5,0", "mmol/l", status="needs_review")])
    after = doc("b", "2026-05-10", [meas("Glukoza", "5,5", "mmol/l", status="auto_ok")])
    r = compare(before, after)
    assert r["export_blocked"] and r["pending"] == 1 and r["rows"][0]["pending_review"]
    other = doc("c", "2026-05-10", [meas("Glukoza", "5,5", "mmol/l")], patient="p2")
    r2 = compare(doc("a", "2026-01-10", [meas("Glukoza", "5,0", "mmol/l")]), other)
    assert r2["export_blocked"] and "same patient" in r2["warnings"][0]


def test_censored_values_have_no_change():
    before = doc("a", "2026-01-10", [meas("TSH", "<0,01", "µIU/ml", qualifier="<")])
    after = doc("b", "2026-05-10", [meas("TSH", "1,2", "µIU/ml")])
    row = compare(before, after)["rows"][0]
    assert row["change"] is None and "detection limit" in row["note"]


@pytest.mark.parametrize("raw, expected", [("=1+1", "'=1+1"), ("+48 123", "'+48 123"), ("-5", "-5"),
                                           ("@SUM(A1)", "'@SUM(A1)"), ("\tx", "'\tx"), ("ok", "ok"), (5.2, 5.2),
                                           (None, ""), (True, "yes")])
def test_formula_injection_is_neutralized(raw, expected):
    assert safe_cell(raw) == expected


def test_csv_and_xlsx_export_numbers_and_escaped_text():
    evil = meas("=HYPERLINK(\"http://x\")", "4,0", "ng/ml")
    before = doc("a", "2026-01-10", [meas("Glukoza", "126", "mg/dl"), evil])
    after = doc("b", "2026-05-10", [meas("Glukoza", "5,5", "mmol/l")])
    r = compare(before, after)
    rows = list(csv.reader(io.StringIO(to_csv(r))))
    header = rows.index(["parameter", "unit", "before", "after", "change", "change_pct", "direction",
                         "before_in_range", "after_in_range", "note", "pending_review", "Review note"])
    assert float(rows[header + 1][3]) == 5.5
    assert rows[header + 2][0].startswith("'=")
    wb = load_workbook(io.BytesIO(to_xlsx(r)))
    ws = wb.active
    data = [row for row in ws.iter_rows(values_only=True)]
    h = data.index(tuple(["parameter", "unit", "before", "after", "change", "change_pct", "direction",
                          "before_in_range", "after_in_range", "note", "pending_review", "Review note"]))
    assert isinstance(data[h + 1][3], float)
    assert data[h + 2][0].startswith("'=") and ws.cell(row=h + 3, column=1).data_type == "s"


def test_rows_carry_display_decimals():
    before = doc("a", "2026-01-10", [meas("Glukoza", "126", "mg/dl"), meas("Ferrytyna", "48,25", "ng/ml")])
    after = doc("b", "2026-05-10", [meas("Glukoza", "5,5", "mmol/l"), meas("Ferrytyna", "40,1", "ng/ml")])
    rows = {r["parameter"]: r for r in compare(before, after)["rows"]}
    assert rows["Fasting glucose"]["decimals"] == D.analytes["glucose"].display_decimals
    assert rows["Ferrytyna"]["decimals"] == 2  # not in the dictionary: as printed
