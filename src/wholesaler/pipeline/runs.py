"""Run and step bookkeeping in ``ops``.

Every write here uses its own short transaction ("autonomous"), separate from the data
transaction of the step being tracked. A step that rolls back still leaves a ``failed``
row with the error, which the previous design could not do (audit DE-026).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import structlog
from sqlalchemy import Engine, text

from wholesaler.config import Mode
from wholesaler.logging import get_logger

log = get_logger(__name__)


@dataclass(frozen=True)
class Run:
    run_id: uuid.UUID
    as_of: date
    mode: Mode


class RunNotFoundError(LookupError):
    pass


def start_run(engine: Engine, as_of: date, mode: Mode) -> Run:
    run = Run(run_id=uuid.uuid4(), as_of=as_of, mode=mode)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO ops.pipeline_runs (run_id, as_of_date, mode, status) "
                "VALUES (:run_id, :as_of, :mode, 'running')"
            ),
            {"run_id": run.run_id, "as_of": as_of, "mode": mode.value},
        )
    log.info("run_started", run_id=str(run.run_id), as_of=as_of.isoformat(), mode=mode.value)
    return run


def get_run(engine: Engine, run_id: uuid.UUID) -> Run:
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT as_of_date, mode FROM ops.pipeline_runs WHERE run_id = :run_id"),
            {"run_id": run_id},
        ).one_or_none()
    if row is None:
        raise RunNotFoundError(f"run {run_id} does not exist")
    return Run(run_id=run_id, as_of=row.as_of_date, mode=Mode(row.mode))


def mark_run_running(engine: Engine, run_id: uuid.UUID) -> None:
    """A retried task resumes a failed run; the run is 'running' again until it finishes."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE ops.pipeline_runs SET status = 'running', finished_at = NULL, error = NULL "
                "WHERE run_id = :run_id"
            ),
            {"run_id": run_id},
        )


def finish_run(engine: Engine, run_id: uuid.UUID, *, error: str | None = None) -> None:
    status = "failed" if error else "succeeded"
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE ops.pipeline_runs SET status = :status, finished_at = now(), error = :error "
                "WHERE run_id = :run_id"
            ),
            {"run_id": run_id, "status": status, "error": error},
        )
    log.info("run_finished", run_id=str(run_id), status=status, error=error)


@dataclass
class StepResult:
    rows_in: int | None = None
    rows_out: int | None = None
    rows_rejected: int | None = None
    metrics: dict[str, Any] = field(default_factory=dict)


@contextmanager
def tracked_step(engine: Engine, run: Run, step: str) -> Iterator[StepResult]:
    """Record a step's start, counts and outcome. Re-running a step increments ``attempt``."""
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO ops.pipeline_run_steps (run_id, step, status)
                VALUES (:run_id, :step, 'running')
                ON CONFLICT (run_id, step) DO UPDATE
                SET attempt = ops.pipeline_run_steps.attempt + 1,
                    status = 'running', started_at = now(), finished_at = NULL,
                    rows_in = NULL, rows_out = NULL, rows_rejected = NULL,
                    metrics = '{}'::jsonb, error = NULL
                """
            ),
            {"run_id": run.run_id, "step": step},
        )
    result = StepResult()
    with structlog.contextvars.bound_contextvars(run_id=str(run.run_id), step=step):
        log.info("step_started")
        try:
            yield result
        except BaseException as exc:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE ops.pipeline_run_steps SET status = 'failed', finished_at = now(), "
                        "error = :error WHERE run_id = :run_id AND step = :step"
                    ),
                    {
                        "run_id": run.run_id,
                        "step": step,
                        "error": f"{type(exc).__name__}: {exc}"[:4000],
                    },
                )
            log.error("step_failed", error=f"{type(exc).__name__}: {exc}")
            raise
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE ops.pipeline_run_steps
                    SET status = 'succeeded', finished_at = now(), rows_in = :rows_in,
                        rows_out = :rows_out, rows_rejected = :rows_rejected,
                        metrics = CAST(:metrics AS jsonb)
                    WHERE run_id = :run_id AND step = :step
                    """
                ),
                {
                    "run_id": run.run_id,
                    "step": step,
                    "rows_in": result.rows_in,
                    "rows_out": result.rows_out,
                    "rows_rejected": result.rows_rejected,
                    "metrics": json.dumps(result.metrics, default=str, sort_keys=True),
                },
            )
        log.info(
            "step_succeeded",
            rows_in=result.rows_in,
            rows_out=result.rows_out,
            rows_rejected=result.rows_rejected,
        )
