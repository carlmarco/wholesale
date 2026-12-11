"""Pipeline steps and the ordered runner used by both the CLI and the Airflow DAG."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

import httpx
from sqlalchemy import Engine, text

from wholesaler.config import Mode, Settings
from wholesaler.extract.fixtures import FixtureTransport, resolve_snapshot_dir
from wholesaler.extract.http import HttpClient
from wholesaler.extract.sources import CODE_VIOLATIONS, FORECLOSURES, PARCELS, TAX_SALES
from wholesaler.pipeline import sqlfiles
from wholesaler.pipeline.dq import dq_gate
from wholesaler.pipeline.extract import extract_source
from wholesaler.pipeline.runs import Run, StepResult, tracked_step

PUBLISH_LOCK_KEY = "wholesaler.publish"


class StepOrderError(RuntimeError):
    pass


@dataclass
class StepContext:
    engine: Engine
    run: Run
    settings: Settings
    transport: httpx.BaseTransport | None = None

    def http_client(self) -> HttpClient:
        transport = self.transport
        if transport is None and self.run.mode is Mode.FIXTURES:
            transport = FixtureTransport(
                resolve_snapshot_dir(self.settings.fixtures_dir, self.run.as_of)
            )
        return HttpClient(
            transport=transport,
            timeout_s=self.settings.http_timeout_s,
            max_attempts=self.settings.http_max_attempts,
            backoff_base_s=self.settings.http_backoff_base_s,
        )


def _params(ctx: StepContext) -> dict:
    return {"run_id": ctx.run.run_id, "as_of": ctx.run.as_of}


def _extract(source: str) -> Callable[[StepContext, StepResult], None]:
    def step(ctx: StepContext, result: StepResult) -> None:
        with ctx.http_client() as client:
            extract_source(ctx.engine, client, ctx.run, source, ctx.settings, result)

    return step


def stage(ctx: StepContext, result: StepResult) -> None:
    """All four sources in one transaction: staging for a run is all-or-nothing."""
    with ctx.engine.begin() as conn:
        missing = (
            conn.execute(
                text(
                    "SELECT s FROM unnest(CAST(:sources AS text[])) s "
                    "WHERE NOT EXISTS (SELECT 1 FROM ops.source_extracts e WHERE e.run_id = :run_id AND e.source = s)"
                ),
                {
                    "run_id": ctx.run.run_id,
                    "sources": [TAX_SALES, FORECLOSURES, CODE_VIOLATIONS, PARCELS],
                },
            )
            .scalars()
            .all()
        )
        if missing:
            raise StepOrderError(f"cannot stage: extract not complete for {missing}")
        for source in (TAX_SALES, FORECLOSURES, PARCELS, CODE_VIOLATIONS):
            sqlfiles.execute(conn, f"staging/{source}.sql", _params(ctx))
        rows = conn.execute(
            text(
                "SELECT source, staged, quarantined FROM ops.v_reconciliation WHERE run_id = :run_id"
            ),
            {"run_id": ctx.run.run_id},
        ).all()
    result.rows_out = sum(r.staged for r in rows)
    result.rows_rejected = sum(r.quarantined for r in rows)
    result.metrics = {r.source: {"staged": r.staged, "quarantined": r.quarantined} for r in rows}


def gate(ctx: StepContext, result: StepResult) -> None:
    checks = dq_gate(ctx.engine, ctx.run, ctx.settings)
    result.metrics = {
        "pass": sum(c.status == "pass" for c in checks),
        "warn": sum(c.status == "warn" for c in checks),
        "fail": 0,
    }


def publish(ctx: StepContext, result: StepResult) -> None:
    with ctx.engine.begin() as conn:
        # Serialises publishes (Airflow vs a manual CLI run); released at commit/rollback.
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": PUBLISH_LOCK_KEY})
        passed = conn.execute(
            text(
                "SELECT count(*) FROM ops.pipeline_run_steps "
                "WHERE run_id = :run_id AND step = 'dq_gate' AND status = 'succeeded'"
            ),
            {"run_id": ctx.run.run_id},
        ).scalar_one()
        if not passed:
            raise StepOrderError("cannot publish: dq_gate has not passed for this run")
        watermark = conn.execute(text("SELECT max(as_of_date) FROM ops.publications")).scalar_one()
        if watermark is not None and ctx.run.as_of < watermark:
            raise StepOrderError(f"cannot publish {ctx.run.as_of}: already published {watermark}")
        sqlfiles.execute(conn, "curated/publish.sql", _params(ctx))
        counts = (
            conn.execute(
                text(
                    """
                SELECT (SELECT count(*) FROM curated.dim_parcel)                                 AS parcels,
                       (SELECT count(*) FROM curated.fct_distress_event WHERE is_current)        AS current_events,
                       (SELECT count(*) FROM curated.fct_distress_event WHERE NOT is_current)    AS retired_events,
                       (SELECT count(*) FROM curated.code_violation WHERE is_current)            AS current_violations
                """
                )
            )
            .mappings()
            .one()
        )
    result.rows_out = counts["parcels"]
    result.metrics = dict(counts)


def _require_published(conn, ctx: StepContext, what: str) -> None:
    ok = conn.execute(
        text("SELECT count(*) FROM ops.publications WHERE as_of_date = :as_of"),
        {"as_of": ctx.run.as_of},
    ).scalar_one()
    if not ok:
        raise StepOrderError(f"cannot {what}: nothing published for {ctx.run.as_of}")


def enrich_spatial(ctx: StepContext, result: StepResult) -> None:
    with ctx.engine.begin() as conn:
        _require_published(conn, ctx, "enrich")
        counts = sqlfiles.execute(
            conn,
            "curated/proximity.sql",
            {**_params(ctx), "radius_m": ctx.settings.proximity_radius_m},
        )
    result.rows_out = counts[-1]


def score(ctx: StepContext, result: StepResult) -> None:
    with ctx.engine.begin() as conn:
        _require_published(conn, ctx, "score")
        has_prox = conn.execute(
            text(
                "SELECT count(*) FROM curated.parcel_violation_proximity WHERE as_of_date = :as_of"
            ),
            {"as_of": ctx.run.as_of},
        ).scalar_one()
        has_geom = conn.execute(
            text("SELECT count(*) FROM curated.dim_parcel WHERE geom IS NOT NULL")
        ).scalar_one()
        if has_geom and not has_prox:
            raise StepOrderError("cannot score: run enrich_spatial for this as_of first")
        counts = sqlfiles.execute(conn, "curated/score.sql", _params(ctx))
        tiers = dict(
            conn.execute(
                text(
                    "SELECT tier, count(*) FROM curated.lead_score_daily WHERE as_of_date = :as_of GROUP BY tier"
                ),
                {"as_of": ctx.run.as_of},
            ).all()
        )
    result.rows_out = counts[-1]
    result.metrics = {"tiers": tiers}


STEPS: dict[str, Callable[[StepContext, StepResult], None]] = {
    "extract_tax_sales": _extract(TAX_SALES),
    "extract_foreclosures": _extract(FORECLOSURES),
    "extract_code_violations": _extract(CODE_VIOLATIONS),
    "extract_parcels": _extract(PARCELS),
    "stage": stage,
    "dq_gate": gate,
    "publish": publish,
    "enrich_spatial": enrich_spatial,
    "score": score,
}
STEP_ORDER: tuple[str, ...] = tuple(STEPS)
GROUPS: dict[str, tuple[str, ...]] = {
    "extract": (
        "extract_tax_sales",
        "extract_foreclosures",
        "extract_code_violations",
        "extract_parcels",
    ),
    "all": STEP_ORDER,
}


def expand_steps(names: Sequence[str]) -> list[str]:
    out: list[str] = []
    for name in names:
        expanded = GROUPS.get(name, (name,))
        for step in expanded:
            if step not in STEPS:
                raise ValueError(
                    f"unknown step {step!r}; choose from {', '.join([*GROUPS, *STEPS])}"
                )
            if step not in out:
                out.append(step)
    return sorted(out, key=STEP_ORDER.index)


def run_steps(ctx: StepContext, names: Sequence[str]) -> None:
    for name in expand_steps(names):
        with tracked_step(ctx.engine, ctx.run, name) as result:
            STEPS[name](ctx, result)
