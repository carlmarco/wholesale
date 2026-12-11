import httpx
import pytest

from tests.conftest import DAY1, FIXTURES, load_snapshot
from wholesaler.extract.errors import SourceIncompleteError, SourceSchemaError
from wholesaler.extract.fixtures import (
    FixtureTransport,
    SnapshotNotFoundError,
    resolve_snapshot_dir,
)
from wholesaler.extract.http import HttpClient
from wholesaler.extract.sources import (
    FORECLOSURES,
    PARCELS,
    SOURCES,
    TAX_SALES,
    arcgis_pages,
    parcel_where_clauses,
    socrata_pages,
    socrata_where,
    strip_pii,
)


def fixture_client(**kw) -> tuple[HttpClient, FixtureTransport]:
    t = FixtureTransport(FIXTURES / DAY1.isoformat(), **kw)
    return HttpClient(transport=t, max_attempts=2, sleep=lambda _: None), t


def test_arcgis_paging_consumes_every_page():
    client, transport = fixture_client()
    pages = list(arcgis_pages(client, SOURCES[FORECLOSURES], page_size=25))
    expected = len(load_snapshot(DAY1)[FORECLOSURES])
    assert sum(len(p) for p in pages) == expected
    assert len(pages) == -(-expected // 25)
    offsets = [
        r.url.params.get("resultOffset")
        for r in transport.requests
        if "resultOffset" in r.url.params
    ]
    assert offsets == [str(i * 25) for i in range(len(pages))]


def test_geojson_paging_uses_nested_exceeded_flag():
    client, _ = fixture_client()
    pages = list(arcgis_pages(client, SOURCES[TAX_SALES], page_size=7))
    assert sum(len(p) for p in pages) == len(load_snapshot(DAY1)[TAX_SALES])


def test_count_mismatch_is_detected():
    def lie_about_count(request):
        if request.url.params.get("returnCountOnly") == "true":
            return httpx.Response(200, json={"count": 9999})
        return None

    client, _ = fixture_client(before_request=lie_about_count)
    with pytest.raises(SourceIncompleteError, match="9999"):
        list(arcgis_pages(client, SOURCES[FORECLOSURES], page_size=50))


def test_arcgis_error_payload_with_http_200_is_an_error():
    def error_body(request):
        if request.url.params.get("returnCountOnly") != "true":
            return httpx.Response(
                200, json={"error": {"code": 500, "message": "Error performing query"}}
            )
        return None

    client, _ = fixture_client(before_request=error_body)
    with pytest.raises(SourceSchemaError, match="ArcGIS error"):
        list(arcgis_pages(client, SOURCES[FORECLOSURES]))


def test_pii_fields_never_leave_the_extractor():
    client, _ = fixture_client()
    for page in arcgis_pages(client, SOURCES[FORECLOSURES], page_size=50):
        for record in page:
            assert (
                not {"BORROWERS_NAME", "TRUSTEE_NAME", "LENDER_PHONE"} & record["attributes"].keys()
            )


def test_strip_pii_is_a_copy():
    spec = SOURCES[PARCELS]
    original = {"attributes": {"PARCEL": "1", "NAME1": "x"}}
    assert strip_pii(spec, original) == {"attributes": {"PARCEL": "1"}}
    assert original["attributes"]["NAME1"] == "x"


def test_parcel_where_clauses_only_contain_validated_ids():
    clauses = list(
        parcel_where_clauses(["282229885002050", "x' OR '1'='1", "282229885002050"], chunk_size=1)
    )
    assert clauses == ["PARCEL IN ('282229885002050')"]


def test_socrata_paging_and_window():
    client, transport = fixture_client()
    where = socrata_where(DAY1, 365)
    pages = list(socrata_pages(client, SOURCES["code_violations"], where=where, page_size=100))
    assert sum(len(p) for p in pages) == len(load_snapshot(DAY1)["code_violations"])
    assert all(
        r.url.params.get("$order") == ":id" for r in transport.requests if "$offset" in r.url.params
    )


def test_snapshot_resolution(tmp_path):
    (tmp_path / "2025-12-01").mkdir()
    (tmp_path / "2025-12-05").mkdir()
    from datetime import date

    assert resolve_snapshot_dir(tmp_path, date(2025, 12, 4)).name == "2025-12-01"
    assert resolve_snapshot_dir(tmp_path, date(2025, 12, 5)).name == "2025-12-05"
    with pytest.raises(SnapshotNotFoundError):
        resolve_snapshot_dir(tmp_path, date(2025, 11, 30))
