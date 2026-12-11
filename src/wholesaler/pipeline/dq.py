"""Blocking data quality gate between staging and curated.

Every check writes a row to ``ops.dq_results``. Any ``fail`` stops the run before publish,
so curated tables keep their previous good state.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Connection, Engine, text

from wholesaler.config import Settings
from wholesaler.extract.sources import ALL_SOURCES, DISTRESS_SOURCES
from wholesaler.pipeline.runs import Run


@dataclass(frozen=True)
class CheckResult:
    check_name: str
    source: str
    status: str  # pass | warn | fail
    observed: float | None
    threshold: float | None
    detail: str


class DQGateFailedError(RuntimeError):
    def __init__(self, failures: list[CheckResult]):
        self.failures = failures
        summary = "; ".join(f"{f.check_name}[{f.source}]: {f.detail}" for f in failures)
        super().__init__(f"{len(failures)} blocking data quality check(s) failed: {summary}")


def _extracts(conn: Connection, run: Run) -> dict[str, dict]:
    rows = conn.execute(
        text("SELECT * FROM ops.v_reconciliation WHERE run_id = :run_id"), {"run_id": run.run_id}
    ).mappings()
    return {r["source"]: dict(r) for r in rows}


def _previous_distinct(conn: Connection, run: Run, source: str) -> int | None:
    return conn.execute(
        text(
            """
            SELECT e.distinct_records
            FROM ops.source_extracts e
            JOIN ops.pipeline_runs r USING (run_id)
            WHERE e.source = :source AND r.status = 'succeeded' AND r.mode = :mode
              AND r.as_of_date < :as_of
            ORDER BY r.as_of_date DESC, r.finished_at DESC
            LIMIT 1
            """
        ),
        {"source": source, "mode": run.mode.value, "as_of": run.as_of},
    ).scalar_one_or_none()


def run_checks(conn: Connection, run: Run, settings: Settings) -> list[CheckResult]:
    results: list[CheckResult] = []
    rec = _extracts(conn, run)

    for source in ALL_SOURCES:
        r = rec.get(source)
        if r is None:
            results.append(
                CheckResult(
                    "extract_complete",
                    source,
                    "fail",
                    None,
                    None,
                    "no completed extract for this run",
                )
            )
            continue
        results.append(
            CheckResult("extract_complete", source, "pass", None, None, "extract completed")
        )

        # 1. Reconciliation: fetched = staged + quarantined + duplicates.
        accounted = r["staged"] + r["quarantined"] + r["duplicates"]
        results.append(
            CheckResult(
                "reconciliation",
                source,
                "pass" if r["balanced"] else "fail",
                accounted,
                r["fetched"],
                f"fetched={r['fetched']} staged={r['staged']} quarantined={r['quarantined']} duplicates={r['duplicates']}",
            )
        )

        # 2. A source that returns nothing is an outage, not "no distress today".
        results.append(
            CheckResult(
                "non_empty",
                source,
                "pass" if r["distinct_records"] > 0 else "fail",
                r["distinct_records"],
                1,
                f"{r['distinct_records']} distinct records",
            )
        )

        # 3. Volume against the previous successful run in the same mode.
        prev = _previous_distinct(conn, run, source)
        if prev:
            ratio = r["distinct_records"] / prev
            results.append(
                CheckResult(
                    "volume_vs_previous",
                    source,
                    "pass" if ratio >= settings.dq_min_volume_ratio else "fail",
                    round(ratio, 4),
                    settings.dq_min_volume_ratio,
                    f"{r['distinct_records']} vs {prev} in previous successful run",
                )
            )
        else:
            results.append(
                CheckResult(
                    "volume_vs_previous", source, "pass", None, None, "no previous successful run"
                )
            )

        # 4. Quarantine rate.
        if r["distinct_records"]:
            q_ratio = r["quarantined"] / r["distinct_records"]
            results.append(
                CheckResult(
                    "quarantine_ratio",
                    source,
                    "pass" if q_ratio <= settings.dq_max_quarantine_ratio else "fail",
                    round(q_ratio, 4),
                    settings.dq_max_quarantine_ratio,
                    f"{r['quarantined']} of {r['distinct_records']} quarantined",
                )
            )

    # 5. Coverage: distress parcels for which the parcel source returned attributes. A low
    #    value usually means parcel ID normalization broke; warn rather than block.
    coverage = conn.execute(
        text(
            """
            WITH d AS (
                SELECT parcel_id FROM staging.stg_tax_sales WHERE run_id = :run_id
                UNION
                SELECT parcel_id FROM staging.stg_foreclosures WHERE run_id = :run_id
            )
            SELECT count(*) AS n,
                   count(*) FILTER (WHERE EXISTS (
                       SELECT 1 FROM staging.stg_parcels p
                       WHERE p.run_id = :run_id AND p.parcel_id = d.parcel_id)) AS matched
            FROM d
            """
        ),
        {"run_id": run.run_id},
    ).one()
    if coverage.n:
        ratio = coverage.matched / coverage.n
        results.append(
            CheckResult(
                "parcel_coverage",
                ",".join(DISTRESS_SOURCES),
                "pass" if ratio >= 0.9 else "warn",
                round(ratio, 4),
                0.9,
                f"{coverage.matched} of {coverage.n} distress parcels have parcel attributes",
            )
        )

    # 6. Publishing must move forward in time (curated "current" flags are as of the latest date).
    watermark = conn.execute(text("SELECT max(as_of_date) FROM ops.publications")).scalar_one()
    ok = watermark is None or run.as_of >= watermark
    results.append(
        CheckResult(
            "as_of_not_before_watermark",
            "*",
            "pass" if ok else "fail",
            None,
            None,
            f"as_of={run.as_of} latest_published={watermark}",
        )
    )
    return results


def dq_gate(engine: Engine, run: Run, settings: Settings) -> list[CheckResult]:
    with engine.begin() as conn:
        results = run_checks(conn, run, settings)
        conn.execute(
            text("DELETE FROM ops.dq_results WHERE run_id = :run_id"), {"run_id": run.run_id}
        )
        for r in results:
            conn.execute(
                text(
                    """
                    INSERT INTO ops.dq_results (run_id, check_name, source, status, observed, threshold, detail)
                    VALUES (:run_id, :check_name, :source, :status, :observed, :threshold, :detail)
                    """
                ),
                {"run_id": run.run_id, **r.__dict__},
            )
    failures = [r for r in results if r.status == "fail"]
    if failures:
        raise DQGateFailedError(failures)
    return results
