"""Survivorship rules for dim_parcel across sources and runs."""

from __future__ import annotations

from datetime import date

from sqlalchemy import text

from tests.conftest import pipeline, write_snapshot
from tests.factories import foreclosure, parcel, tax_sale, violation

D1, D2, D3 = date(2025, 12, 1), date(2025, 12, 2), date(2025, 12, 3)
P = "282229000000001"  # display form 29-22-28-0000-00-001
Q = "282229000000002"
R = "282229000000003"  # anchor: keeps every source non-empty so the DQ gate passes
A, B, C = (-81.3800, 28.5400), (-81.3810, 28.5410), (-81.3820, 28.5420)


def dim(engine, pid):
    with engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT situs_address, address_source, total_mkt, geom_source, ST_X(geom) AS lon, ST_Y(geom) AS lat "
                "FROM curated.dim_parcel WHERE parcel_id = :p"
            ),
            {"p": pid},
        ).one()


def snap(tmp_path, day, *, parcels, foreclosures, tax_sales):
    anchor_ts = tax_sale("2025-0", "29-22-28-0000-00-003")
    return write_snapshot(
        tmp_path,
        day,
        {
            "parcels": [*parcels, parcel(R)],
            "foreclosures": foreclosures,
            "tax_sales": [*tax_sales, anchor_ts],
            "code_violations": [violation("CE25-000001", date(2025, 11, 1))],
        },
    )


def test_priority_null_handling_and_upgrade(db, settings, tmp_path):
    fc_p = foreclosure(P, date(2025, 10, 1), address="999 OTHER ST", lonlat=B)
    ts_p = tax_sale("2025-1", "29-22-28-0000-00-001", lonlat=C)
    ts_q = tax_sale("2025-2", "29-22-28-0000-00-002", lonlat=C)

    # Day 1: P from all three sources; Q from tax sale only.
    settings.fixtures_dir = snap(
        tmp_path, D1, parcels=[parcel(P, lonlat=A)], foreclosures=[fc_p], tax_sales=[ts_p, ts_q]
    )
    pipeline(db, settings, D1)
    p = dim(db, P)
    assert (p.situs_address, p.address_source, p.geom_source) == (
        "100 MAIN ST",
        "parcels",
        "parcels",
    )
    assert (round(p.lon, 4), round(p.lat, 4)) == A
    assert dim(db, Q).geom_source == "tax_sales"

    # Day 2: the parcel source no longer returns P (and nothing for Q); a foreclosure for Q arrives.
    # P keeps its higher-priority address, point and value; Q's point is upgraded.
    fc_q = foreclosure(Q, date(2025, 11, 20), address="5 SIDE ST", lonlat=B)
    snap(tmp_path, D2, parcels=[], foreclosures=[fc_p, fc_q], tax_sales=[ts_p, ts_q])
    settings.dq_min_volume_ratio = 0.0  # this scenario deliberately shrinks a source
    pipeline(db, settings, D2)
    p = dim(db, P)
    assert (p.situs_address, p.address_source, p.geom_source, int(p.total_mkt)) == (
        "100 MAIN ST",
        "parcels",
        "parcels",
        200000,
    )
    q = dim(db, Q)
    assert (q.geom_source, q.situs_address, q.address_source) == (
        "foreclosures",
        "5 SIDE ST",
        "foreclosures",
    )

    # Day 3: the parcel source returns P again with a new address and a NULL value.
    # Same-rank source replaces the address; NULL never replaces a value.
    snap(
        tmp_path,
        D3,
        parcels=[parcel(P, address="101 MAIN ST", total_mkt=None, lonlat=A)],
        foreclosures=[fc_p],
        tax_sales=[ts_p],
    )
    pipeline(db, settings, D3)
    p = dim(db, P)
    assert (p.situs_address, int(p.total_mkt)) == ("101 MAIN ST", 200000)


def test_result_does_not_depend_on_record_order(db, settings, tmp_path):
    older = foreclosure(P, date(2025, 1, 1), address="1 OLD ST", lonlat=B, oid=1)
    newer = foreclosure(P, date(2025, 6, 1), address="2 NEW ST", lonlat=C, oid=2)
    ts = [tax_sale("2025-9", "29-22-28-0000-00-001")]

    results = []
    for order in ([older, newer], [newer, older]):
        # Swap OBJECTIDs so the server returns the filings in the other order.
        a, b = (dict(order[0]), dict(order[1]))
        a["attributes"] = {**a["attributes"], "OBJECTID": 1}
        b["attributes"] = {**b["attributes"], "OBJECTID": 2}
        from tests.conftest import truncate_all

        truncate_all(db)
        settings.fixtures_dir = snap(
            tmp_path / str(len(results)), D1, parcels=[], foreclosures=[a, b], tax_sales=ts
        )
        pipeline(db, settings, D1)
        results.append(tuple(dim(db, P)))
    assert results[0] == results[1]
    assert results[0][0] == "2 NEW ST"  # latest filing wins within the foreclosure source
