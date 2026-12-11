"""Test fixtures. Database tests run against a real PostgreSQL + PostGIS built by Alembic.

Set ``WHOLESALE_TEST_ADMIN_URL`` to a URL of a role that may create databases, e.g.
``postgresql+psycopg://postgres:postgres@localhost:5432/postgres``. A throwaway database is
created for the session and dropped afterwards. Without it, database tests are skipped.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, create_engine, make_url, text

from alembic import command
from wholesaler.config import REPO_ROOT, Mode, Settings
from wholesaler.pipeline.runs import Run, finish_run, start_run
from wholesaler.pipeline.steps import StepContext, run_steps

FIXTURES = REPO_ROOT / "tests" / "fixtures" / "snapshots"
DAY1 = date(2025, 12, 1)
DAY2 = date(2025, 12, 2)

DATA_SCHEMAS = ("raw", "staging", "curated", "ops")


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    admin = os.environ.get("WHOLESALE_TEST_ADMIN_URL")
    if not admin:
        pytest.skip("WHOLESALE_TEST_ADMIN_URL not set; database tests skipped")
    name = f"wholesale_test_{uuid.uuid4().hex[:8]}"
    admin_engine = create_engine(admin, isolation_level="AUTOCOMMIT")
    with admin_engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    url = make_url(admin).set(database=name).render_as_string(hide_password=False)
    try:
        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
        command.upgrade(cfg, "head")
        yield url
    finally:
        with admin_engine.connect() as conn:
            conn.execute(
                text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :n"),
                {"n": name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        admin_engine.dispose()


@pytest.fixture(scope="session")
def engine(database_url: str) -> Iterator[Engine]:
    eng = create_engine(database_url, pool_pre_ping=True)
    yield eng
    eng.dispose()


def truncate_all(engine: Engine) -> None:
    with engine.begin() as conn:
        tables = (
            conn.execute(
                text(
                    "SELECT format('%I.%I', schemaname, tablename) FROM pg_tables "
                    "WHERE schemaname = ANY(:schemas)"
                ),
                {"schemas": list(DATA_SCHEMAS)},
            )
            .scalars()
            .all()
        )
        conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))


@pytest.fixture
def db(engine: Engine) -> Engine:
    """Empty data tables before each test (schema stays)."""
    truncate_all(engine)
    return engine


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(
        database_url=database_url, fixtures_dir=FIXTURES, page_size=40, http_backoff_base_s=0.0
    )


def pipeline(
    engine: Engine,
    settings: Settings,
    as_of: date,
    *,
    transport=None,
    steps=("all",),
    run: Run | None = None,
) -> Run:
    """Run steps like the CLI does: failures mark the run failed and re-raise."""
    run = run or start_run(engine, as_of, Mode.FIXTURES)
    try:
        run_steps(
            StepContext(engine=engine, run=run, settings=settings, transport=transport), list(steps)
        )
    except Exception as exc:
        finish_run(engine, run.run_id, error=str(exc))
        raise
    if "all" in steps or "score" in steps:
        finish_run(engine, run.run_id)
    return run


CURATED_TABLES = (
    "curated.dim_parcel",
    "curated.fct_distress_event",
    "curated.code_violation",
    "curated.parcel_violation_proximity",
    "curated.lead_score_daily",
)


def curated_checksums(engine: Engine) -> dict[str, str]:
    out = {}
    with engine.connect() as conn:
        for t in CURATED_TABLES:
            out[t] = conn.execute(
                text(
                    f"SELECT coalesce(md5(string_agg(x::text, '|' ORDER BY x::text)), 'empty') FROM {t} x"
                )
            ).scalar_one()
    return out


def write_snapshot(root: Path, day: date, data: dict[str, list[dict]]) -> Path:
    d = root / day.isoformat()
    d.mkdir(parents=True, exist_ok=True)
    for source, records in data.items():
        (d / f"{source}.json").write_text(json.dumps({"source": source, "records": records}))
    return root


def load_snapshot(day: date) -> dict[str, list[dict]]:
    d = FIXTURES / day.isoformat()
    return {p.stem: json.loads(p.read_text())["records"] for p in d.glob("*.json")}
