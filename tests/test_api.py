"""Contract tests for the read-only API."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from tests.conftest import DAY1, DAY2, pipeline
from wholesaler.api.app import app, get_conn


@pytest.fixture
def client(db, settings):
    pipeline(db, settings, DAY1)
    pipeline(db, settings, DAY2)

    def conn_override():
        with db.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            yield conn

    app.dependency_overrides[get_conn] = conn_override
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_leads_default_to_latest_date_and_are_ranked(client):
    body = client.get("/leads", params={"limit": 10}).json()
    assert body["as_of_date"] == DAY2.isoformat()
    scores = [i["score"] for i in body["items"]]
    assert scores == sorted(scores, reverse=True)
    assert body["total"] >= len(body["items"])
    assert set(body["items"][0]) == {
        "parcel_id",
        "score",
        "tier",
        "components",
        "situs_address",
        "situs_city",
        "total_mkt",
    }


def test_leads_pagination_is_stable_and_complete(client):
    total = client.get("/leads", params={"limit": 1}).json()["total"]
    seen = []
    for offset in range(0, total, 37):
        seen += [
            i["parcel_id"]
            for i in client.get("/leads", params={"limit": 37, "offset": offset}).json()["items"]
        ]
    assert len(seen) == len(set(seen)) == total


def test_leads_filter_by_tier_and_date(client):
    body = client.get("/leads", params={"as_of": DAY1.isoformat(), "tier": "B"}).json()
    assert body["as_of_date"] == DAY1.isoformat()
    assert all(i["tier"] == "B" for i in body["items"])


def test_parcel_profile(client):
    pid = client.get("/leads", params={"limit": 1}).json()["items"][0]["parcel_id"]
    body = client.get(f"/parcels/{pid}").json()
    assert body["parcel_id"] == pid
    assert body["current_events"], "a scored parcel has at least one current event"
    assert body["latest_score"]["as_of_date"] == DAY2.isoformat()


@pytest.mark.parametrize(
    ("path", "status"), [("/parcels/282229000000000", 404), ("/parcels/not-an-id", 422)]
)
def test_parcel_errors(client, path, status):
    assert client.get(path).status_code == status


def test_runs_and_reconciliation(client):
    runs = client.get("/runs").json()
    assert runs["total"] == 2
    assert [r["as_of_date"] for r in runs["items"]] == [DAY2.isoformat(), DAY1.isoformat()]
    rec = client.get(f"/runs/{runs['items'][0]['run_id']}/reconciliation").json()
    assert {s["source"] for s in rec["sources"]} == {
        "tax_sales",
        "foreclosures",
        "parcels",
        "code_violations",
    }
    assert all(s["balanced"] for s in rec["sources"])
    assert any(d["check_name"] == "reconciliation" for d in rec["dq_results"])
    assert client.get(f"/runs/{uuid.uuid4()}/reconciliation").status_code == 404


def test_api_is_read_only(client):
    assert client.post("/leads").status_code == 405
