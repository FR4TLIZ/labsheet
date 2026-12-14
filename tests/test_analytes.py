import pytest

from labsheet.analytes import alternative_reading, fold, load_dictionary, parse_number

D = load_dictionary()


# One test per conversion factor from SPEC.md.
@pytest.mark.parametrize(
    "key, value, unit, expected",
    [
        ("glucose", 90.08, "mg/dl", 5.0),  # mmol/l = mg/dl / 18.016
        ("glucose", 5.0, "mmol/L", 5.0),
        ("chol_total", 193.35, "mg/dl", 5.0),  # mmol/l = mg/dl / 38.67
        ("ldl", 116.01, "mg/dL", 3.0),
        ("hdl", 38.67, "mg/dl", 1.0),
        ("triglycerides", 177.14, "mg/dl", 2.0),  # mmol/l = mg/dl / 88.57
        ("creatinine", 1.0, "mg/dl", 88.4),  # µmol/l = mg/dl * 88.4
        ("creatinine", 88.4, "umol/l", 88.4),
        ("hba1c", 6.5, "%", 10.93 * 6.5 - 23.5),  # mmol/mol = 10.93 * % - 23.5
        ("hba1c", 48, "mmol/mol", 48),
        ("estradiol", 100, "pg/ml", 367.1),  # pmol/l = pg/ml * 3.671
        ("progesterone", 10, "ng/ml", 31.8),  # nmol/l = ng/ml * 3.180
        ("amh", 2, "ng/ml", 14.28),  # pmol/l = ng/ml * 7.14
        ("tsh", 1.52, "mIU/l", 1.52),  # µIU/ml = mIU/l
        ("tsh", 1.52, "uIU/mL", 1.52),
        ("tsh", 1.52, "μIU/ml", 1.52),
        ("fsh", 6.1, "IU/l", 6.1),  # mIU/ml = IU/l
        ("lh", 6.1, "mIU/mL", 6.1),
        ("weight", 200, "lb", 90.72),  # kg = lb * 0.4536
        ("egfr", 95, "ml/min/1,73m²", 95),
        ("bmi", 31.2, "kg/m²", 31.2),
    ],
)
def test_conversion_to_canonical(key, value, unit, expected):
    got, unit_label = D.to_canonical(key, value, unit)
    assert got == pytest.approx(expected, rel=1e-3)
    assert unit_label == D.analytes[key].unit


def test_prolactin_is_never_converted_between_ng_and_miu():
    assert D.to_canonical("prolactin", 12.0, "ng/ml") == (12.0, "ng/ml")
    value, unit = D.to_canonical("prolactin", 250.0, "mIU/l")
    assert value == 250.0 and unit == "mIU/l"  # kept in its own unit
    assert D.is_known_unit("prolactin", "mIU/l") and not D.is_convertible("prolactin", "mIU/l")


def test_unknown_unit_is_not_converted():
    assert D.to_canonical("glucose", 5.0, "g/l") == (None, None)
    assert not D.is_known_unit("glucose", "IU/l")


@pytest.mark.parametrize(
    "raw, key",
    [
        ("Tyreotropina (TSH)", "tsh"),
        ("TSH 3-generacji", "tsh"),
        ("Glukoza na czczo", "glucose"),
        ("GLUKOZA  W SUROWICY", "glucose"),
        ("Cholesterol LDL", "ldl"),
        ("Cholesterol frakcji HDL", "hdl"),
        ("Cholesterol", "chol_total"),
        ("Trójglicerydy", "triglycerides"),
        ("Trojglicerydy", "triglycerides"),
        ("Hormon anty-Müllerowski (AMH)", "amh"),
        ("Masa ciała", "weight"),
        ("Fasting glucose", "glucose"),
        ("Aminotransferaza alaninowa (ALT)", "alt"),
        ("Witamina D (25-OH)", None),
        ("Ferrytyna", None),
    ],
)
def test_name_matching(raw, key):
    assert D.match(raw) == key


def test_fold_handles_polish_letters():
    assert fold("Łódź – Żółć") == "lodz zolc"


@pytest.mark.parametrize(
    "raw, value, qualifier",
    [
        ("1,52", 1.52, None),
        ("1.52", 1.52, None),
        ("<0,1", 0.1, "<"),
        ("> 90", 90.0, ">"),
        ("135", 135.0, None),
        ("1 250", 1250.0, None),
        ("1.234,5", 1234.5, None),
        ("abc", None, None),
        ("", None, None),
    ],
)
def test_parse_number(raw, value, qualifier):
    assert parse_number(raw) == (value, qualifier)


def test_alternative_reading_for_three_decimals():
    assert alternative_reading("1.250") == 1250.0
    assert alternative_reading("1,250") == 1250.0
    assert alternative_reading("1,25") is None
    assert alternative_reading("12.5") is None


def test_every_analyte_has_canonical_unit_among_units():
    for a in D.analytes.values():
        assert a.unit_key in a.units, a.key
        assert a.plausible[0] < a.plausible[1]


def test_profiles_reference_known_analytes():
    for profile, keys in D.profiles.items():
        for k in keys:
            assert k in D.analytes, (profile, k)


def test_every_analyte_has_display_decimals():
    for a in D.analytes.values():
        assert 0 <= a.display_decimals <= 3, a.key
