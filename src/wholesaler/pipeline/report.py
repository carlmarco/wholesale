"""Counts-only run report (safe to publish as a CI artifact: no record-level data)."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Engine, text


def run_report(engine: Engine, run_id: uuid.UUID) -> dict[str, Any]:
    p = {"run_id": run_id}
    with engine.connect() as conn:
        run = (
            conn.execute(
                text(
                    "SELECT run_id, as_of_date, mode, status, started_at, finished_at, error "
                    "FROM ops.pipeline_runs WHERE run_id = :run_id"
                ),
                p,
            )
            .mappings()
            .one()
        )
        steps = (
            conn.execute(
                text(
                    "SELECT step, attempt, status, rows_in, rows_out, rows_rejected, "
                    "round(extract(epoch FROM finished_at - started_at)::numeric, 2) AS seconds, error "
                    "FROM ops.pipeline_run_steps WHERE run_id = :run_id ORDER BY started_at"
                ),
                p,
            )
            .mappings()
            .all()
        )
        reconciliation = (
            conn.execute(
                text(
                    "SELECT source, fetched, duplicates, staged, quarantined, balanced "
                    "FROM ops.v_reconciliation WHERE run_id = :run_id ORDER BY source"
                ),
                p,
            )
            .mappings()
            .all()
        )
        quarantine = (
            conn.execute(
                text(
                    "SELECT source, rule, count(*) AS n FROM ops.quarantine WHERE run_id = :run_id "
                    "GROUP BY source, rule ORDER BY source, rule"
                ),
                p,
            )
            .mappings()
            .all()
        )
        dq = (
            conn.execute(
                text(
                    "SELECT check_name, source, status, observed, threshold, detail FROM ops.dq_results "
                    "WHERE run_id = :run_id ORDER BY status DESC, check_name, source"
                ),
                p,
            )
            .mappings()
            .all()
        )
        tiers = (
            conn.execute(
                text(
                    "SELECT tier, count(*) AS n FROM curated.lead_score_daily WHERE as_of_date = :as_of "
                    "GROUP BY tier ORDER BY tier"
                ),
                {"as_of": run["as_of_date"]},
            )
            .mappings()
            .all()
        )
    return {
        "run": {k: (str(v) if v is not None else None) for k, v in run.items()},
        "steps": [dict(s) for s in steps],
        "reconciliation": [dict(r) for r in reconciliation],
        "quarantine": [dict(q) for q in quarantine],
        "dq_results": [dict(d) for d in dq],
        "lead_tiers": {t["tier"]: t["n"] for t in tiers},
    }


def _table(rows: list[dict[str, Any]], columns: list[str]) -> str:
    if not rows:
        return "_none_\n"
    head = "| " + " | ".join(columns) + " |\n|" + "---|" * len(columns) + "\n"
    body = "".join(
        "| " + " | ".join("" if r.get(c) is None else str(r.get(c)) for c in columns) + " |\n"
        for r in rows
    )
    return head + body


def to_markdown(report: dict[str, Any]) -> str:
    r = report["run"]
    out = [
        f"# Pipeline run {r['run_id']}\n",
        f"as_of `{r['as_of_date']}` · mode `{r['mode']}` · status **{r['status']}**\n",
    ]
    if r.get("error"):
        out.append(f"\nError: `{r['error']}`\n")
    out.append(
        "\n## Steps\n\n"
        + _table(
            report["steps"],
            ["step", "attempt", "status", "rows_in", "rows_out", "rows_rejected", "seconds"],
        )
    )
    out.append(
        "\n## Reconciliation (fetched = staged + quarantined + duplicates)\n\n"
        + _table(
            report["reconciliation"],
            ["source", "fetched", "staged", "quarantined", "duplicates", "balanced"],
        )
    )
    out.append(
        "\n## Quarantine by rule\n\n" + _table(report["quarantine"], ["source", "rule", "n"])
    )
    out.append(
        "\n## Data quality gate\n\n"
        + _table(
            report["dq_results"],
            ["check_name", "source", "status", "observed", "threshold", "detail"],
        )
    )
    tiers = [{"tier": k, "parcels": v} for k, v in report["lead_tiers"].items()]
    out.append("\n## Lead tiers\n\n" + _table(tiers, ["tier", "parcels"]))
    return "".join(out)
