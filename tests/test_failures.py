"""Failure injection: outages, crashes, rollbacks, bad batches and concurrency."""

from __future__ import annotations

import copy
import threading
import time

import httpx
import pytest
from sqlalchemy import text

from tests.conftest import (
    DAY1,
    DAY2,
    FIXTURES,
    curated_checksums,
    load_snapshot,
    pipeline,
    truncate_all,
    write_snapshot,
)
from wholesaler.extract.errors import SourceUnavailableError
from wholesaler.extract.fixtures import FixtureTransport
from wholesaler.pipeline import sqlfiles
from wholesaler.pipeline.dq import DQGateFailedError
from wholesaler.pipeline.runs import get_run


def run_status(engine, run_id):
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT status, error FROM ops.pipeline_runs WHERE run_id = :r"), {"r": run_id}
        ).one()


def test_source_outage_fails_the_run_and_leaves_curated_untouched(db, settings):
    pipeline(db, settings, DAY1)
    before = curated_checksums(db)

    def outage(request: httpx.Request):
        return httpx.Response(503) if "MapServer/44" in request.url.path else None

    transport = FixtureTransport(FIXTURES / DAY2.isoformat(), before_request=outage)
    with pytest.raises(SourceUnavailableError):
        pipeline(db, settings, DAY2, transport=transport)

    assert curated_checksums(db) == before
    with db.connect() as conn:
        step = conn.execute(
            text(
                "SELECT status, error FROM ops.pipeline_run_steps WHERE step = 'extract_foreclosures' ORDER BY started_at DESC LIMIT 1"
            )
        ).one()
        failed_runs = conn.execute(
            text("SELECT count(*) FROM ops.pipeline_runs WHERE status = 'failed'")
        ).scalar_one()
    assert step.status == "failed" and "SourceUnavailableError" in step.error
    assert failed_runs == 1


def test_crash_mid_extract_then_resume_matches_a_clean_run(db, settings):
    pipeline(db, settings, DAY1)
    clean = curated_checksums(db)
    truncate_all(db)

    pages_served = {"n": 0}

    def crash_on_third_violation_page(request: httpx.Request):
        if "$offset" in request.url.params:
            pages_served["n"] += 1
            if pages_served["n"] == 3:
                raise RuntimeError("simulated worker crash")
        return None

    crashing = FixtureTransport(
        FIXTURES / DAY1.isoformat(), before_request=crash_on_third_violation_page
    )
    with pytest.raises(RuntimeError, match="simulated worker crash"):
        run = pipeline(db, settings, DAY1, transport=crashing)
    with db.connect() as conn:
        run_id = conn.execute(text("SELECT run_id FROM ops.pipeline_runs")).scalar_one()
        partial = conn.execute(
            text(
                "SELECT count(*) FROM raw.extract_manifest WHERE run_id = :r AND source = 'code_violations'"
            ),
            {"r": run_id},
        ).scalar_one()
        complete = conn.execute(
            text(
                "SELECT count(*) FROM ops.source_extracts WHERE run_id = :r AND source = 'code_violations'"
            ),
            {"r": run_id},
        ).scalar_one()
    assert partial == 2 * settings.page_size  # two pages landed before the crash
    assert complete == 0  # ...and the extract is not marked complete

    run = get_run(db, run_id)
    pipeline(db, settings, DAY1, run=run)  # retry the same run, like an Airflow task retry
    assert curated_checksums(db) == clean
    with db.connect() as conn:
        attempts = conn.execute(
            text(
                "SELECT attempt FROM ops.pipeline_run_steps WHERE run_id = :r AND step = 'extract_code_violations'"
            ),
            {"r": run_id},
        ).scalar_one()
    assert attempts == 2


def test_publish_failure_rolls_back_every_curated_table(db, settings, monkeypatch):
    pipeline(db, settings, DAY1)
    day1 = curated_checksums(db)

    real_load = sqlfiles.load

    def failing_load(name):
        sql = real_load(name)
        # Fail after dim_parcel, the events and the violations have been written.
        return (
            sql.replace(
                "INSERT INTO ops.publications", "SELECT 1/0;\n\nINSERT INTO ops.publications"
            )
            if name == "curated/publish.sql"
            else sql
        )

    monkeypatch.setattr(sqlfiles, "load", failing_load)
    with pytest.raises(Exception, match="division by zero"):
        run = pipeline(db, settings, DAY2)
    assert curated_checksums(db) == day1

    monkeypatch.setattr(sqlfiles, "load", real_load)
    with db.connect() as conn:
        run_id = conn.execute(
            text("SELECT run_id FROM ops.pipeline_runs WHERE as_of_date = :d"), {"d": DAY2}
        ).scalar_one()
    run = get_run(db, run_id)
    pipeline(db, settings, DAY2, steps=("publish", "enrich_spatial", "score"), run=run)
    assert run_status(db, run_id).status == "succeeded"
    resumed = curated_checksums(db)

    truncate_all(db)
    pipeline(db, settings, DAY1)
    pipeline(db, settings, DAY2)
    assert curated_checksums(db) == resumed


def test_empty_source_blocks_publish(db, settings, tmp_path):
    data = load_snapshot(DAY1)
    data["tax_sales"] = []
    settings.fixtures_dir = write_snapshot(tmp_path, DAY1, data)
    with pytest.raises(DQGateFailedError, match=r"non_empty\[tax_sales\]"):
        pipeline(db, settings, DAY1)
    assert all(v == "empty" for v in curated_checksums(db).values())


def test_volume_drop_blocks_publish(db, settings, tmp_path):
    day1 = load_snapshot(DAY1)
    day2 = copy.deepcopy(day1)
    day2["foreclosures"] = day2["foreclosures"][:30]
    write_snapshot(tmp_path, DAY1, day1)
    settings.fixtures_dir = write_snapshot(tmp_path, DAY2, day2)
    pipeline(db, settings, DAY1)
    before = curated_checksums(db)
    with pytest.raises(DQGateFailedError, match=r"volume_vs_previous\[foreclosures\]"):
        pipeline(db, settings, DAY2)
    assert curated_checksums(db) == before


def test_schema_drift_renamed_field_is_quarantined_and_blocks(db, settings, tmp_path):
    data = load_snapshot(DAY1)
    for f in data["tax_sales"]:
        f["properties"]["USER_PARCEL_ID"] = f["properties"].pop("USER_PARCEL")
    settings.fixtures_dir = write_snapshot(tmp_path, DAY1, data)
    with pytest.raises(DQGateFailedError, match=r"quarantine_ratio\[tax_sales\]"):
        pipeline(db, settings, DAY1)
    with db.connect() as conn:
        rules = (
            conn.execute(
                text("SELECT DISTINCT rule FROM ops.quarantine WHERE source = 'tax_sales'")
            )
            .scalars()
            .all()
        )
    assert rules == ["invalid_parcel_id"]


def test_schema_drift_new_field_is_preserved_in_raw(db, settings, tmp_path):
    data = load_snapshot(DAY1)
    for f in data["foreclosures"]:
        f["attributes"]["NEW_SOURCE_FIELD"] = "added upstream"
    settings.fixtures_dir = write_snapshot(tmp_path, DAY1, data)
    pipeline(db, settings, DAY1)
    with db.connect() as conn:
        n = conn.execute(
            text(
                "SELECT count(*) FROM raw.source_records WHERE source = 'foreclosures' AND payload->'attributes' ? 'NEW_SOURCE_FIELD'"
            )
        ).scalar_one()
    assert n == len(data["foreclosures"])


def test_concurrent_publishes_are_serialised(db, settings):
    run = pipeline(db, settings, DAY1, steps=("extract", "stage", "dq_gate"))
    holder = db.connect()
    trans = holder.begin()
    holder.execute(text("SELECT pg_advisory_xact_lock(hashtext('wholesaler.publish'))"))

    done = threading.Event()
    errors = []

    def publish():
        try:
            pipeline(db, settings, DAY1, steps=("publish",), run=run)
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)
        finally:
            done.set()

    t = threading.Thread(target=publish)
    t.start()
    time.sleep(1.0)
    assert not done.is_set(), "publish should wait for the advisory lock"
    trans.rollback()
    holder.close()
    t.join(timeout=30)
    assert done.is_set() and not errors
