# ADR 0001: Raw → staging → curated in one PostgreSQL + PostGIS database

**Status:** accepted

## Context
The previous version upserted scraper output straight into entity tables. Each source overwrote the others, a failed run could not be replayed, and bad records vanished in per-row `try/except` (audit DE-003, DE-008, DE-011). The data volume is about 10^5 rows per day.

## Decision
Use one PostgreSQL 16 + PostGIS database with four schemas:
- `raw`: append-only. Each payload is stored once, keyed by its content hash (`raw.source_records`). A per-run manifest (`raw.extract_manifest`) records which payloads each run saw.
- `staging`: typed per-source tables, rebuilt for each run. Every rejected record lands in `ops.quarantine` with a named rule.
- `curated`: conformed tables, written in a single publish transaction after a blocking DQ gate.
- `ops`: runs, steps, per-source extract counts, DQ results, publications. These are written in their own transactions, so failures are recorded even when the data transaction rolls back.

## Consequences
- Any run can be re-staged and re-published from `raw` without calling the sources again.
- `fetched = staged + quarantined + duplicates` is checked for every source on every run (`ops.v_reconciliation`).
- One engine means one transaction model. There is no warehouse or lake to keep consistent with it.
- Scale ceiling: a single node. That is adequate at this volume; see the non-goals in `audit/TARGET_ARCHITECTURE.md`.
