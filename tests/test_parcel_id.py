import pytest
from sqlalchemy import text

from wholesaler.parcel_id import normalize_parcel_id

CASES = [
    ("29-22-28-8850-02-050", "282229885002050"),  # display -> GIS (S-T-R reversed)
    ("282229885002050", "282229885002050"),
    (" 282115000000249 ", "282115000000249"),
    ("01-20-34-0000-00-001", "342001000000001"),
    ("37-22-28-8850-02-050", None),  # section 37 does not exist
    ("29-19-28-8850-02-050", None),  # township outside the county
    ("29-22-26-8850-02-050", None),  # range outside the county
    ("29222888500205", None),  # 14 digits
    ("29-22-28-885-02-050", None),
    ("", None),
    (None, None),
    ("abc", None),
]


@pytest.mark.parametrize(("raw", "expected"), CASES)
def test_normalize_parcel_id(raw, expected):
    assert normalize_parcel_id(raw) == expected


def test_display_and_gis_formats_join():
    assert normalize_parcel_id("29-22-28-8850-02-050") == normalize_parcel_id("282229885002050")


def test_stripping_dashes_gives_a_different_valid_parcel():
    """The previous implementation removed dashes. That key is well-formed (range 29,
    township 22, section 28), so it does not fail: it points at a different parcel."""
    stripped = "29-22-28-8850-02-050".replace("-", "")
    assert normalize_parcel_id(stripped) == stripped
    assert stripped != normalize_parcel_id("29-22-28-8850-02-050")


@pytest.mark.parametrize(("raw", "expected"), CASES)
def test_sql_normalizer_matches_python(engine, raw, expected):
    with engine.connect() as conn:
        got = conn.execute(text("SELECT staging.normalize_parcel_id(:v)"), {"v": raw}).scalar_one()
    assert got == expected
