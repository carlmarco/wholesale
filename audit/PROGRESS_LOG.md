# Audit Progress Log

Working log so the audit can resume across context windows. Newest entries at the bottom.

| Step | Status | Notes |
|---|---|---|
| 1. Repository discovery and inventory | done | 244 files, 37 commits, ~25k LOC Python + ~12k lines docs |
| 2. Architecture reconstruction | done | |
| 3. Subsystem static analysis | done | |
| 4. Runtime verification | done | venv (py3.11) + local Postgres 16 + PostGIS being installed in scratchpad |
| 5. Findings consolidation | done | |
| 6. Scoring | done | |
| 7. Target architecture | done | |
| 8. Remediation plan | done | |
| 9. Interview readiness | done | |

## Log

- 2026-12-10: Started. Branch `claude/exciting-wright-4pzlou`. No Docker daemon in audit container; Postgres 16 binaries present, PostGIS not preinstalled.
- Env: venv py3.11 at scratchpad/venv (unpinned reqs resolved to Airflow 3.4, pandas 3.1, SQLAlchemy 2.1). Throwaway Postgres 16.16 + PostGIS 3.4.2 at /var/tmp/wholesale_audit_pg, port 55432. DBs: `wholesaler` (alembic head), `wholesaler_ca` (create_all).
- DONE: models/migrations/loaders/repository/session read. Repros r1 (loader on migrated schema), r2 (idempotency/null clobber/history/bulk_upsert) in scratchpad/repro with outputs.
- DONE: pytest full run: 264 collected, 236 passed, 28 failed (log scratchpad/pytest_full.log). DB tests use SQLite in-memory.
- DONE: ML subsystem (subagent), spot-checked label leakage + dangling symlink.
- PENDING: DAGs, scrapers, ingestion/enrichment/geo, seed merger, scoring, API/security (subagent running), docs-vs-code.
- DONE: DAGs (all 8), scrapers, ingestion, enrichment, seed merger, dedup, geo, DQ DAG, API/security (subagent, spot-checked auth secret + analysis.py:139).
- DONE: repros r3 (transformation DAG coordinate wipe), r4 (scrapers swallow network errors), alembic downgrade test (NameError). DAG modules import OK under Airflow 3.4 venv from repo root.
- Blockers: no Docker daemon (compose unverified); external ArcGIS/Socrata hosts blocked by sandbox network policy (and live collection out of scope).
- NEXT: write audit/*.md deliverables.
- DONE: all deliverables written (EXECUTIVE_SUMMARY, CURRENT_ARCHITECTURE, FINDINGS DE-001..DE-042, VERIFICATION, TARGET_ARCHITECTURE, REMEDIATION_PLAN, INTERVIEW_READINESS). Audit complete; remediation NOT started pending owner approval.
