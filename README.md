# wholesaler

[![ci](https://github.com/carlmarco/wholesale/actions/workflows/ci.yml/badge.svg)](https://github.com/carlmarco/wholesale/actions/workflows/ci.yml)

A batch geospatial data pipeline. It combines four public sources about property distress in Orange County, Florida into a parcel-level dataset on PostgreSQL + PostGIS:
- tax deed applications
- foreclosure filings
- property appraiser parcels
- City of Orlando code violations

The output is:
- a parcel dimension
- snapshot-diffed distress events
- code-violation proximity per parcel
- a transparent heuristic lead score per day

Real estate wholesaling is the domain. The engineering is the point: layered storage, reconciliation, a blocking data quality gate, idempotent reruns, failure recovery and spatial indexing, each backed by a test.

```mermaid
flowchart LR
  subgraph sources[Sources: ArcGIS REST x3, Socrata]
  end
  FX[(pseudonymized<br/>fixture snapshots)]
  sources -->|live| X
  FX -->|fixtures| X
  X["extract<br/>retries · paging · count reconcile<br/>PII fields dropped"] --> R[(raw<br/>append-only, content-hashed<br/>+ per-run manifest)]
  R --> S[(staging<br/>typed SQL models)]
  S -. rejects .-> Q[(ops.quarantine<br/>rule per record)]
  S --> G{{DQ gate<br/>blocking}}
  G -->|pass| C[(curated<br/>dim_parcel · fct_distress_event<br/>code_violation)]
  C -->|ST_DWithin + GiST| P[(parcel_violation_proximity)]
  P --> L[(lead_score_daily)]
  L --> API[read-only API]
  G -. results .-> O[(ops: runs, steps,<br/>dq_results, reconciliation)]
```

## Quick start

Requirements: [uv](https://docs.astral.sh/uv/) and Docker. No credentials or network access to the county is needed: the demo replays committed fixture snapshots.

```bash
make install
```

```bash
make demo
```

`make demo` does the following:
1. Starts PostGIS and applies the migration.
2. Runs the full pipeline for two fixture days (2025-12-01, 2025-12-02).
3. Reruns day 2, which is a no-op on curated data.
4. Prints a counts-only report: steps, reconciliation, quarantine by rule, DQ results and lead tiers.

| command | what it does |
|---|---|
| `make test` | 75 tests against a throwaway PostGIS database built by Alembic |
| `make api` | read-only API on http://127.0.0.1:8000/docs |
| `make airflow-test` | runs the Airflow DAG once, with Airflow in its own virtualenv |
| `make benchmark` | re-measures `docs/BENCHMARK.md` on your machine |

The CLI is the single entry point. Airflow, CI and the tests all call the same code:

```bash
uv run wholesale run --as-of 2025-12-01 --mode fixtures            # all steps, new run
uv run wholesale run --run-id <uuid> --steps publish,enrich_spatial,score   # resume
uv run wholesale report --run-id <uuid>
```

## Guarantees and the tests that check them

| guarantee | how | test |
|---|---|---|
| Every fetched record is staged, quarantined with a named rule, or counted as a duplicate | `ops.v_reconciliation`; blocking DQ check | `test_pipeline.py::test_full_run_reconciles_every_source` |
| Rerunning a date is a no-op on curated data | content-hashed raw, per-run staging replace, natural-key upserts | `test_rerunning_the_same_as_of_is_a_no_op_on_curated` (table checksums) |
| A failure leaves curated at the previous good state | publish is one transaction | `test_failures.py::test_publish_failure_rolls_back_every_curated_table` |
| A crashed run resumes to the same result as a clean run | partial extracts are invisible until complete; retries replace them | `test_crash_mid_extract_then_resume_matches_a_clean_run` |
| An outage is a failure, never "no data today" | typed errors after bounded retries; non-empty and volume checks | `test_source_outage_…`, `test_empty_source_blocks_publish`, `test_volume_drop_blocks_publish` |
| Schema drift is caught, not silently nulled | missing field → quarantine → quarantine-rate gate; new fields kept in raw | `test_schema_drift_*` |
| Events missing from the latest snapshot are retired, not deleted | snapshot diff with `first_seen_as_of` / `last_seen_as_of` / `is_current` | `test_snapshot_diff_retires_missing_events_and_keeps_history` |
| A lower-priority source never overwrites a higher one, and NULL never overwrites a value | survivorship rank + `COALESCE` in the upsert | `test_survivorship.py` (also order-independence) |
| Spatial results are right at the radius boundary, and the query can use the index | `ST_DWithin` on geography; GiST on `(geom::geography)` | `test_spatial.py` |
| Two publishes cannot interleave; dates cannot go backwards | advisory lock; watermark check | `test_concurrent_publishes_are_serialised`, `test_publishing_an_older_date_is_refused` |
| No personal names or phone numbers are stored | fields excluded from queries and stripped before raw | `test_no_pii_reaches_the_database`, `test_pii_fields_never_leave_the_extractor` |
| Extraction pages completely and retries correctly | resultOffset / `$offset` paging checked against server count; `Retry-After`; fail fast on 4xx | `test_sources.py`, `test_http.py` |

The DAG has its own structure tests (`tests/test_dag.py`). CI also runs it end to end with `airflow dags test` on two consecutive days.

## Orchestration: one Airflow 3 DAG, run on GitHub Actions

`dags/wholesale_daily.py` is a thin scheduler:
- Each task calls `wholesale run --run-id … --steps <step>`, and XCom carries only the run_id.
- The run for a data interval uses its end as `as_of`.
- `max_active_runs=1`.
- Extracts retry with exponential backoff. The DQ gate never retries. The report always runs.

Airflow is installed from the official constraints file in its own virtualenv, separate from the pipeline's ([ADR 0003](docs/adr/0003-airflow-scope.md)).

`.github/workflows/pipeline.yml` runs the DAG daily on GitHub's runners, or on demand:

| setting | default | how to change it |
|---|---|---|
| database | an ephemeral PostGIS service | set the `PIPELINE_DATABASE_URL` secret to keep history |
| mode | `fixtures` | the dispatch input or the `WHOLESALE_MODE` repository variable |

The job summary and the uploaded artifact contain counts only.

## Read-only API

`uvicorn wholesaler.api.app:app` serves four endpoints over the curated layer. It is a local demo: no authentication, read-only transactions.

| endpoint | returns |
|---|---|
| `GET /parcels/{parcel_id}` | parcel attributes, current distress events, latest score |
| `GET /leads?as_of=&tier=&limit=&offset=` | ranked leads for a date (default: latest) |
| `GET /runs?limit=&offset=` | pipeline runs, newest first |
| `GET /runs/{run_id}/reconciliation` | per-source counts and DQ results |

Contract tests: `tests/test_api.py`.

## Results

**Fixture run, day 1**

| source | fetched | quarantined | rule |
|---|---|---|---|
| tax sales | 60 | 0 | |
| foreclosures | 117 | 7 | `invalid_parcel_id` (real filings with no parcel number) |
| parcels | 150 | 0 | |
| code violations | 600 | 18 | `missing_coordinates` (synthetic) |

- The output is 170 curated parcels.
- The DQ gate **warns** that 20 of 170 distress parcels have no parcel-appraiser attributes.

**Day 2** retires 2 tax deed applications and 3 foreclosure filings, adds 2 filings, counts 1 duplicate row, and stores only the 28 changed payloads in raw.

**Parcel ID formats.** The tax-sale source writes parcel IDs as `SS-TT-RR-…` (section, township, range). The other sources write them as `RRTTSS…`. The previous code stripped the dashes, which yields a different but *valid* parcel ID, so the error never surfaced. `wholesaler/parcel_id.py` explains the rule and validates against the county's PLSS grid.

**Spatial benchmark** ([`docs/BENCHMARK.md`](docs/BENCHMARK.md), measured in a shared cloud container), counting violations within 0.25 mi of each parcel:

| method | 1,000 × 10,000 |
|---|---|
| Python haversine loop (the previous approach) | 5.9 s |
| the same SQL without an index | 14.0 s (*slower*, because spheroid distance is expensive) |
| with a GiST index on `geom::geography` | 0.05 s |

The indexed query handles 10,000 × 100,000 in 4.3 s.

## Design decisions

- [0001: raw → staging → curated in one PostGIS database](docs/adr/0001-layered-postgres.md)
- [0002: plain SQL plus a small runner instead of dbt](docs/adr/0002-sql-transforms-without-dbt.md)
- [0003: one Airflow DAG over the CLI, run on GitHub Actions](docs/adr/0003-airflow-scope.md)
- [0004: pseudonymized fixtures replayed through the real HTTP client](docs/adr/0004-fixtures-and-pseudonymization.md)
- [0005: survivorship and snapshot semantics](docs/adr/0005-survivorship-and-snapshots.md), including the assumptions still to verify against live data
- [0006: proximity on geography with GiST](docs/adr/0006-spatial-approach.md)

## Data, privacy and limitations

**Sources:**
- Orange County ArcGIS REST: the Tax Sale FeatureServer, and Public_Dynamic MapServer layers 44 (foreclosures) and 216 (parcels).
- City of Orlando Socrata dataset `k6e8-nw6w` (code enforcement).

**Privacy.** Borrower, trustee and owner names and phone numbers are never requested or stored. Fixtures are pseudonymized with keyed HMAC ([method](docs/data/PSEUDONYMIZATION.md)). Code violations in the fixtures are synthetic. Earlier commits that contained personal data were removed from git history.

**Live mode is unverified.** The extractor follows each API's documented paging and was exercised only against fixtures, because the county endpoints were unreachable from the build environment. Field names come from the earlier scrapers. Dispatch the pipeline workflow in `live` mode and read its report before relying on it.

**Other limitations:**
- The lead score is a ranking heuristic, not a model; no outcome labels exist.
- Violations are linked to parcels by distance, not parcel polygons.
- Parcel attributes are current-state, not SCD2.
- Live sources keep no history, so backfill is only possible from data this pipeline has already stored.

## Project history

The previous version of this repository had:
- two competing pipelines
- ML models trained without labels
- a dashboard
- documentation describing behaviour that did not exist

[`audit/`](audit/EXECUTIVE_SUMMARY.md) is the engineering audit of that version, with reproduction scripts. This version is the rebuild that the audit's remediation plan proposed.

---

Built with the help of [Claude Code](https://claude.com/claude-code) (audit, implementation, tests and documentation).
