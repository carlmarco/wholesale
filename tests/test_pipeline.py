"""End-to-end behaviour of the pipeline on the committed fixtures (PostGIS required)."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from tests.conftest import DAY1, DAY2, curated_checksums, pipeline
from wholesaler.pipeline.dq import DQGateFailedError


def scalar(engine, sql, **params):
    with engine.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


def test_full_run_reconciles_every_source(db, settings):
    run = pipeline(db, settings, DAY1)
    with db.connect() as conn:
        rows = (
            conn.execute(
                text("SELECT * FROM ops.v_reconciliation WHERE run_id = :r"), {"r": run.run_id}
            )
            .mappings()
            .all()
        )
        status = conn.execute(
            text("SELECT status FROM ops.pipeline_runs WHERE run_id = :r"), {"r": run.run_id}
        ).scalar_one()
    assert status == "succeeded"
    assert {r["source"] for r in rows} == {
        "tax_sales",
        "foreclosures",
        "parcels",
        "code_violations",
    }
    for r in rows:
        assert r["fetched"] == r["staged"] + r["quarantined"] + r["duplicates"], r
        assert r["balanced"]


def test_known_defects_are_quarantined_with_a_rule(db, settings):
    run = pipeline(db, settings, DAY1)
    with db.connect() as conn:
        rules = dict(
            conn.execute(
                text(
                    "SELECT source || ':' || rule, count(*) FROM ops.quarantine WHERE run_id = :r GROUP BY 1"
                ),
                {"r": run.run_id},
            ).all()
        )
    # Real defect: foreclosure filings without a parcel number. Synthetic: violations without coordinates.
    assert rules["foreclosures:invalid_parcel_id"] > 0
    assert rules["code_violations:missing_coordinates"] > 0


def test_rerunning_the_same_as_of_is_a_no_op_on_curated(db, settings):
    pipeline(db, settings, DAY1)
    first = curated_checksums(db)
    pipeline(db, settings, DAY1)
    assert curated_checksums(db) == first
    # And raw stored nothing new: every payload was already known.
    assert (
        scalar(
            db,
            "SELECT count(*) FROM raw.source_records WHERE first_run_id <> (SELECT run_id FROM ops.pipeline_runs ORDER BY started_at LIMIT 1)",
        )
        == 0
    )


def test_snapshot_diff_retires_missing_events_and_keeps_history(db, settings):
    pipeline(db, settings, DAY1)
    day1_events = scalar(db, "SELECT count(*) FROM curated.fct_distress_event")
    pipeline(db, settings, DAY2)
    with db.connect() as conn:
        retired = conn.execute(
            text(
                "SELECT source, count(*) FROM curated.fct_distress_event WHERE NOT is_current GROUP BY source"
            )
        ).all()
        retired = dict(retired)
        stale = conn.execute(
            text(
                "SELECT count(*) FROM curated.fct_distress_event WHERE NOT is_current AND last_seen_as_of <> :d1"
            ),
            {"d1": DAY1},
        ).scalar_one()
        new = conn.execute(
            text("SELECT count(*) FROM curated.fct_distress_event WHERE first_seen_as_of = :d2"),
            {"d2": DAY2},
        ).scalar_one()
    # Fixture day 2 drops 2 tax deed applications and 3 foreclosure filings, adds 2 filings.
    assert retired == {"tax_sales": 2, "foreclosures": 3}
    assert stale == 0
    assert new == 2
    assert scalar(db, "SELECT count(*) FROM curated.fct_distress_event") == day1_events + 2


def test_changed_payloads_are_stored_once_and_unchanged_ones_not_at_all(db, settings):
    pipeline(db, settings, DAY1)
    before = scalar(db, "SELECT count(*) FROM raw.source_records")
    run2 = pipeline(db, settings, DAY2)
    with db.connect() as conn:
        new = dict(
            conn.execute(
                text("SELECT source, new_payloads FROM ops.source_extracts WHERE run_id = :r"),
                {"r": run2.run_id},
            ).all()
        )
        dupes = conn.execute(
            text(
                "SELECT duplicates FROM ops.source_extracts WHERE run_id = :r AND source = 'foreclosures'"
            ),
            {"r": run2.run_id},
        ).scalar_one()
    assert new["tax_sales"] == 1  # one deed status change
    assert new["foreclosures"] == 2  # two new filings
    assert new["code_violations"] == 10 + 15  # ten closed, fifteen new
    assert dupes == 1
    assert scalar(db, "SELECT count(*) FROM raw.source_records") == before + sum(new.values())


def test_status_change_is_reflected_in_curated(db, settings):
    pipeline(db, settings, DAY1)
    pipeline(db, settings, DAY2)
    assert (
        scalar(
            db,
            "SELECT count(*) FROM curated.fct_distress_event WHERE source = 'tax_sales' AND is_current AND status = 'Lands Available' "
            "AND first_seen_as_of = :d1",
            d1=DAY1,
        )
        >= 1
    )


def test_publishing_an_older_date_is_refused(db, settings):
    pipeline(db, settings, DAY2)
    before = curated_checksums(db)
    with pytest.raises(DQGateFailedError, match="as_of_not_before_watermark"):
        pipeline(db, settings, DAY1)
    assert curated_checksums(db) == before


def test_no_pii_reaches_the_database(db, settings):
    pipeline(db, settings, DAY1)
    leaked = scalar(
        db,
        """
        SELECT count(*) FROM raw.source_records
        WHERE payload::text ~ '(BORROWERS_NAME|TRUSTEE_NAME|LENDER_PHONE|NAME1|NAME2|SYNTHETIC (BORROWER|TRUSTEE|OWNER))'
        """,
    )
    assert leaked == 0


def test_every_curated_geometry_is_valid_and_in_county(db, settings):
    pipeline(db, settings, DAY1)
    assert (
        scalar(
            db,
            "SELECT count(*) FROM curated.dim_parcel WHERE geom IS NOT NULL AND NOT staging.in_county(geom)",
        )
        == 0
    )
    assert scalar(db, "SELECT count(*) FROM curated.dim_parcel WHERE geom IS NULL") == 0


def test_steps_refuse_to_run_out_of_order(db, settings):
    from wholesaler.pipeline.steps import StepOrderError

    with pytest.raises(StepOrderError, match="extract not complete"):
        pipeline(db, settings, DAY1, steps=("stage",))
    run = pipeline(db, settings, DAY1, steps=("extract", "stage"))
    with pytest.raises(StepOrderError, match="dq_gate has not passed"):
        pipeline(db, settings, DAY1, steps=("publish",), run=run)


def test_parcels_extract_requires_distress_sources(db, settings):
    from wholesaler.pipeline.extract import ExtractPrerequisiteError

    with pytest.raises(ExtractPrerequisiteError):
        pipeline(db, settings, DAY1, steps=("extract_parcels",))
