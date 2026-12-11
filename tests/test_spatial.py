"""PostGIS proximity: boundary correctness and index usage."""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import text

from wholesaler.pipeline import sqlfiles

AS_OF = date(2025, 12, 1)
RADIUS = 402.336
ORIGIN = "ST_SetSRID(ST_MakePoint(-81.38, 28.54), 4326)"


def put_violation(
    conn, case_id, metres_north, *, is_open=True, is_current=True, opened=date(2025, 6, 1)
):
    conn.execute(
        text(
            f"""
            INSERT INTO curated.code_violation
                (case_id, case_type, case_status, is_open, opened_date, geom, first_seen_as_of, last_seen_as_of, is_current)
            VALUES (:id, 'Housing', 'x', :open, :opened,
                    ST_Project({ORIGIN}::geography, :d, 0)::geometry, :as_of, :as_of, :cur)
            """
        ),
        {
            "id": case_id,
            "open": is_open,
            "opened": opened,
            "d": metres_north,
            "as_of": AS_OF,
            "cur": is_current,
        },
    )


@pytest.fixture
def scene(db):
    with db.begin() as conn:
        conn.execute(
            text(
                f"INSERT INTO curated.dim_parcel (parcel_id, geom, geom_source, first_seen_as_of, last_seen_as_of) "
                f"VALUES ('282229000000001', {ORIGIN}, 'parcels', :d, :d)"
            ),
            {"d": AS_OF},
        )
        put_violation(conn, "in_400", 400.0)
        put_violation(conn, "in_402", 402.0)
        put_violation(conn, "out_402_7", 402.7)
        put_violation(conn, "out_405", 405.0)
        put_violation(conn, "closed_100", 100.0, is_open=False)
        put_violation(conn, "retired_50", 50.0, is_current=False)
        put_violation(conn, "future_60", 60.0, opened=date(2025, 12, 5))
    return db


def test_radius_boundary_and_filters(scene):
    with scene.begin() as conn:
        sqlfiles.execute(conn, "curated/proximity.sql", {"as_of": AS_OF, "radius_m": RADIUS})
        row = (
            conn.execute(text("SELECT * FROM curated.parcel_violation_proximity")).mappings().one()
        )
    assert row["n_violations"] == 3  # in_400, in_402, closed_100
    assert row["n_open_violations"] == 2
    assert row["nearest_case_id"] == "closed_100"  # retired and not-yet-opened cases are ignored
    assert float(row["nearest_violation_m"]) == pytest.approx(100.0, abs=0.2)


def test_rerun_replaces_rows_for_the_date(scene):
    with scene.begin() as conn:
        for _ in range(2):
            sqlfiles.execute(conn, "curated/proximity.sql", {"as_of": AS_OF, "radius_m": RADIUS})
        assert (
            conn.execute(
                text("SELECT count(*) FROM curated.parcel_violation_proximity")
            ).scalar_one()
            == 1
        )


def test_query_shape_can_use_the_geography_gist_index(scene):
    """On fixture-sized tables the planner rightly prefers a seq scan, so disable it to prove the
    predicates are index-compatible (a cast or function on the wrong side would make this fail)."""
    stmt = sqlfiles.statements(sqlfiles.load("curated/proximity.sql"))[1]
    select = stmt[stmt.index("SELECT") :]
    with scene.begin() as conn:
        conn.execute(text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join(
            conn.execute(text("EXPLAIN " + select), {"as_of": AS_OF, "radius_m": RADIUS}).scalars()
        )
    assert "code_violation_geog_gist" in plan
