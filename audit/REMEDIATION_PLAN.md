# Remediation Plan

There are three scenarios. Each one builds on the previous: scenario 2 includes all of scenario 1, and scenario 3 includes all of scenario 2. The tasks are ordered by:
1. engineering risk removed
2. hiring value
3. cost

Estimates assume someone who already knows this codebase, Python, SQL and basic Airflow, and include writing the tests. They are estimates, not measurements.

**Recommended scenario: 2 (30 h)**, given the two-month job search. If the hours are not available, stop at the end of scenario 1. Cutting scenario 2 midway leaves the project worse than finishing scenario 1, so do not stop partway through it.

---

## Scenario 1: Minimum viable rehabilitation (10 h)

**Goal:** stop the system corrupting data, make tests and CI truthful, and make the repository honest. No new architecture.

| # | Task | Depends on | Effort | Closes |
|---|---|---|---:|---|
| 1.1 | **Cut scope.** Delete the ML stacks and artifacts, the dashboard, API auth/cache/predictions, Redis/Celery, the path-A DAGs (`daily_property_ingestion`, `daily_transformation_pipeline`), `src/data_ingestion`, `graph/`, the root `UPDATED_PROFITABILITY_SCORER.py`, the destructive script, and the overstated docs. Move PII fixtures out and replace them with synthetic ones. | — | 1.5 | DE-004, DE-011 (partial), DE-015, DE-027, DE-028 (working tree), DE-030–032, DE-034–036 |
| 1.2 | **Pin and package.** `pyproject.toml`, `uv.lock`, Python 3.12 everywhere, `pip install -e .`, drop `sys.path` hacks. | — | 1.0 | DE-019 |
| 1.3 | **One schema source.** Squash to a new Alembic baseline generated from the models. `alembic check` passes. Downgrade works. Remove the SQLite shims from `base.py`, `loaders.py` and `repository.py`. | 1.2 | 2.0 | DE-001, DE-018 |
| 1.4 | **Postgres-backed tests.** A pytest fixture that creates a PostGIS database and runs `alembic upgrade head`. Port the existing DB/ETL tests. Mark live-network tests `@live` and exclude them by default. Delete or fix the 28 failing tests. | 1.3 | 2.0 | DE-017 |
| 1.5 | **Correctness fixes in place:** | 1.4 | 3.0 | DE-002, DE-003, DE-005, DE-006, DE-007, DE-021, DE-022, DE-023, DE-024 |
| | • scrapers raise typed errors, use a urllib3 `Retry` adapter, and paginate ArcGIS (`resultOffset` / `exceededTransferLimit`) | | | |
| | • upserts use `COALESCE(excluded.x, t.x)` and set `updated_at` | | | |
| | • history upsert on `(lead_score_id, snapshot_date)`, with the duplicate snapshot task removed | | | |
| | • run tracking in its own session | | | |
| | • per-batch transactions instead of per-row catch | | | |
| | • `health_check` uses `text()` | | | |
| | • timestamps are UTC-aware | | | |
| 1.6 | **CI green.** One workflow: lint (ruff), `alembic upgrade head` + `check` on `postgis/postgis:16-3.4`, then pytest. Make it a required check. | 1.4, 1.5 | 0.5 | DE-017 |

**Expected engineering improvement**
- Removes all six Critical defects and the misleading surface area.
- Weighted score moves from about 2.5 to about 4.5.

**Expected hiring value**
- Low to moderate. The project stops raising red flags, but it is still a generic "scrape to Postgres" pipeline.
- The honest README and green CI are the main gains.

**Acceptance criteria**
- `alembic upgrade head && alembic check && alembic downgrade base && alembic upgrade head` passes in CI.
- All tests pass on PostGIS. No test imports SQLite.
- Regression tests exist for R1–R4 (`audit/repro`) and pass.
- No file in the repository contains a real person's name; checked by a grep guard over the fixtures.
- The README makes no claim that is not tested.

**Tests required**
- Loader on a migrated schema (R1).
- Idempotent rerun with identical counts plus advancing `updated_at`; NULL-does-not-overwrite (R2).
- Scraper returns 503 → retries, then raises; paginated responses fully consumed (R4 inverted).
- Same-day double scoring succeeds (DE-006).

**Remaining limitations**
- No raw layer or replay.
- No quarantine.
- PostGIS still unused.
- Orchestration only partly fixed; the seed DAG still uses fixed file paths.
- No offline demo dataset.

---

## Scenario 2: Professional portfolio rehabilitation (30 h). Recommended.

**Goal:** implement the core of `TARGET_ARCHITECTURE.md`: raw → staging → curated layers, a blocking DQ gate, PostGIS enrichment, one correct Airflow DAG, and a reproducible offline demo.

| # | Task | Depends on | Effort | Closes |
|---|---|---|---:|---|
| 1.1–1.6 | Scenario 1 | — | 10.0 | (as above) |
| 2.1 | **Fixture mode and CLI.** Record and pseudonymize about 1–5k parcels of source responses (paged ArcGIS JSON, Socrata pages) into `tests/fixtures/snapshots/<date>/`. Add a transport adapter so the same HTTP client replays them. Add `wholesale run --as-of --mode fixtures|live --steps`. | 1.5 | 3.0 | DE-008 (partial), reproducibility |
| 2.2 | **Raw layer and ops tables.** `raw.source_records` with a payload hash and `run_id`; `ops.pipeline_runs` and `ops.pipeline_run_steps` in autonomous transactions; structlog run binding. | 2.1 | 2.5 | DE-008, DE-026, DE-037 (partial) |
| 2.3 | **Staging and quarantine.** One SQL model per source (typed casts, explicit date parsing, `geom` construction, parcel ID normalization). Rule-based rejects to `ops.quarantine`. Per-stage reconciliation counts. | 2.2 | 4.0 | DE-016, DE-039, DE-022 |
| 2.4 | **DQ gate.** Blocking SQL assertions (§7 of the target architecture) written to `ops.dq_results`; publish only on pass. Delete `data_quality_checks.py`. | 2.3 | 1.5 | DE-014 |
| 2.5 | **Curated publish.** `dim_parcel` with documented survivorship; `fct_distress_event` with snapshot diffing (`first_seen_run`, `last_seen_run`, `is_current`); `lead_score_daily` keyed `(parcel_id, as_of_date)`. One transaction plus an advisory lock. Retire `etl/loaders.py`, `seed_merger.py`, `enriched_seeds`. | 2.4 | 4.0 | DE-003, DE-011, DE-020, DE-025 |
| 2.6 | **PostGIS enrichment and benchmark.** `geom` columns with GiST indexes; `parcel_violation_proximity` via `ST_DWithin` / KNN; correctness tests against hand-computed distances. A benchmark script comparing the old pandas loop with SQL with and without the index on the same synthetic data. Commit the results and `EXPLAIN ANALYZE` output. | 2.5 | 3.5 | DE-013 |
| 2.7 | **Single Airflow DAG.** Airflow 3.x custom image from the official constraints, LocalExecutor, `wholesale_daily` calling CLI steps with `{{ data_interval_end }}`, `max_active_runs=1`, retries with backoff, an `on_failure_callback`. Compose reduced to postgres + airflow. CI runs `airflow dags list-import-errors` and `airflow dags test` in fixtures mode. | 2.5 | 1.5 | DE-009, DE-010, DE-012, DE-029 |

Total: 30 h.

**Expected engineering improvement**
- Weighted score of about 7, a credible professional portfolio.
- Correctness, idempotency, recovery and lineage are demonstrated by tests rather than asserted.

**Expected hiring value**
- High for DE I, and credible for DE II screening.
- The project gives concrete material for typical DE interview topics:
  - layered modelling
  - idempotency
  - backfill semantics
  - data quality gates
  - spatial indexing, with a measured result
  - schema migrations
  - failure recovery
- Also relevant to integration-engineer roles: paging, retries, schema drift handling and contracts.

**Acceptance criteria**
- `git clone && make demo`, needing only Docker, completes in fixtures mode in under 5 minutes with no credentials, and prints a reconciliation report.
- Running `wholesale run --as-of D` twice leaves curated tables identical. Checked by comparing a checksum of each table (`md5(string_agg(... ORDER BY pk))`).
- Killing the process mid-extract or mid-publish and rerunning yields the same curated state as a clean run.
- For every source and run: `raw_in = staged + quarantined + duplicate`.
- A parcel removed from the run-2 fixture is `is_current = false`, with its history retained.
- The benchmark doc reports real measured timings from the author's machine, with hardware noted.
- CI green, covering migrations, unit tests, integration tests on PostGIS, and the DAG test.

**Tests required.** Everything from scenario 1, plus:
- reconciliation property per source
- idempotency of the whole pipeline (table checksums)
- interruption at each step boundary (subprocess kill or exception injection)
- schema drift: missing field leads to quarantine; new unknown field is preserved in raw and staged
- empty-source failure
- duplicate source records
- spatial correctness at the radius boundary
- survivorship permutation test
- DAG structure test
- `airflow dags test` end to end

**Remaining limitations**
- No SCD2 history for parcel attributes.
- Violations resolved by proximity only, not point-in-parcel.
- No API.
- Live mode depends on county endpoints that can change without notice; this is documented.
- Lead score remains a heuristic.

---

## Scenario 3: Comprehensive rehabilitation (60 h)

**Goal:** deepen the platform where it adds signal: spatial entity resolution, history, stronger verification, and one thin consumer API. Optionally dbt.

| # | Task | Depends on | Effort |
|---|---|---|---:|
| 1.x–2.x | Scenario 2 | — | 30.0 |
| 3.1 | **Spatial entity resolution for violations.** Fetch parcel polygons (layer 216 geometry). Point-in-polygon `ST_Contains` match, with nearest-parcel-within-N-m as a fallback. A `parcel_match` crosswalk with method and distance; match-rate reporting. | 2.6 | 5.0 |
| 3.2 | **SCD2 for `dim_parcel`** (owner, market value, address): `valid_from`/`valid_to`, plus a point-in-time view `dim_parcel_as_of(date)`. | 2.5 | 3.0 |
| 3.3 | **Failure-injection suite.** DB restart during publish (testcontainers pause), network faults (toxiproxy or a fake transport), concurrent publish (advisory-lock test), disk-full simulation of the staging temp table where feasible. | 2.7 | 4.0 |
| 3.4 | **Observability.** `wholesale report`, a freshness view, a webhook alert, and a run-summary markdown artifact per run in CI. | 2.2 | 3.0 |
| 3.5 | **Read-only API.** FastAPI with 3–4 endpoints over curated views (`/parcels/{id}`, `/leads?as_of=`, `/runs`, `/runs/{id}/reconciliation`), with contract tests and pagination. No auth; documented as a local demo. | 2.5 | 4.0 |
| 3.6 | **dbt (optional).** Port the staging and curated SQL to dbt-postgres models with schema tests and generated lineage docs. Keep the CLI runner as the Airflow entry point. Do this only if the author will be ready to answer dbt questions in depth. | 2.5 | 5.0 |
| 3.7 | **Point-in-time feature table.** As a downstream consumer (`features.parcel_features_daily`), built only from data available as of each date, with a leakage test. No model. | 3.2 | 2.0 |
| 3.8 | **Scale benchmark.** Synthetic 1M violations and 300k parcels; index versus no index; `geography` versus projected `geometry` (EPSG:2881) `ST_DWithin`; results committed. | 2.6 | 2.0 |
| 3.9 | **Property-based tests (Hypothesis)** for parcel ID normalization, date parsing and survivorship invariants. | 1.4 | 1.0 |
| 3.10 | **ADRs and README polish.** 5–6 ADRs (layering, Postgres-only, Airflow scope, fixtures, survivorship, spatial approach). | all | 1.0 |

Total: 60 h.

**Expected engineering improvement**
- Weighted score of about 8. Strong verification, real spatial entity resolution, and temporal correctness.

**Expected hiring value**
- High for DE II, and differentiating against tutorial projects.
- Spatial entity resolution and SCD2 with point-in-time correctness are topics many candidates cannot discuss from first-hand work.

**Acceptance criteria.** Scenario 2's criteria, plus:
- violation→parcel match rate reported with method breakdown
- `dim_parcel_as_of('D')` reproduces a past state exactly
- the failure-injection suite passes in CI
- API contract tests pass
- if 3.6 is done, `dbt build` passes in CI with tests

**Remaining limitations**
- Still single-node by design.
- Live sources remain a dependency outside the project's control.
- No outcome data for predictive modelling.

---

## Prioritization rationale

1. **Scenario 1 tasks are ordered by data-corruption risk.** 1.1 removes the coordinate-wiping DAG and the destructive dedup immediately, for 1.5 hours. 1.3 and 1.4 come before 1.5 because fixes without real-database tests would repeat the original mistake.
2. **In scenario 2, fixtures (2.1) come first** because every later acceptance criterion depends on deterministic offline input.
3. **PostGIS (2.6) comes after the curated layer** because spatial enrichment must read a trustworthy `dim_parcel`. It is also the most interview-differentiating task, so it is not cut.
4. **Airflow (2.7) comes last** because once the CLI is correct, orchestration is a thin layer. If time runs out, it is the safest item to drop (see `TARGET_ARCHITECTURE.md` §10).
5. **dbt is optional and late** (3.6). It improves the tests and lineage docs but adds a second toolchain. It adds no correctness the SQL runner and pytest do not already give.
