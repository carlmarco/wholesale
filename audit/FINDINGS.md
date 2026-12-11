# Findings Register

**Severity:**
- Critical: corrupts or loses data, or blocks the pipeline outright.
- High: materially undermines correctness, reliability or credibility.
- Medium
- Low

**Classification:**
- Confirmed defect: reproduced, or certain from the code.
- Suspected defect: strong evidence, not executed.
- Architectural risk
- Missing capability
- Improvement

**Effort** is in engineering hours, for remediation within the target architecture (`TARGET_ARCHITECTURE.md`).

Repro scripts are in `audit/repro/`. Execution details are in `VERIFICATION.md`.

## Summary

| ID | Title | Severity | Classification |
|---|---|---|---|
| DE-001 | ORM models and Alembic schema diverge; loaders fail on a migrated database | Critical | Confirmed defect |
| DE-002 | Per-record error handling inside one transaction poisons the batch and erases the run record | Critical | Confirmed defect |
| DE-003 | Upserts overwrite good values with NULL from partial sources | Critical | Confirmed defect |
| DE-004 | Daily transformation DAG nulls every property's coordinates and discards enrichment | Critical | Confirmed defect |
| DE-005 | Scrapers turn source failures into successful empty results | Critical | Confirmed defect |
| DE-006 | Lead-score history is written twice per day; scoring DAG fails deterministically and is not rerunnable | Critical | Confirmed defect |
| DE-007 | ArcGIS queries have no pagination; results silently truncated at the server cap | High | Suspected defect |
| DE-008 | No raw/landing layer; source provenance is not preserved | High | Missing capability |
| DE-009 | Intermediate files at fixed paths; overlapping runs and backfills clobber each other | High | Confirmed defect |
| DE-010 | ExternalTaskSensors are misaligned with their upstream schedules | High | Confirmed defect |
| DE-011 | Two competing ingestion pipelines write the same tables with opposite merge semantics | High | Architectural risk |
| DE-012 | Compose Airflow cannot import or run project code | High | Suspected defect |
| DE-013 | PostGIS installed but no spatial query exists; proximity is an O(P×V) Python loop | High | Architectural risk |
| DE-014 | Data-quality DAG queries a non-existent column and can never fail the pipeline | High | Confirmed defect |
| DE-015 | Address-based dedup soft-deletes distinct parcels irreversibly | High | Suspected defect |
| DE-016 | Code-violation seeds have no parcel key; most are dropped; synthetic market values injected | High | Confirmed defect |
| DE-017 | Tests run on SQLite; 28 fail; CI has never executed | High | Confirmed defect |
| DE-018 | Migration chain is not reversible and was reconstructed after the fact | High | Confirmed defect |
| DE-019 | Unpinned dependencies and inconsistent Python/Airflow versions | High | Confirmed defect |
| DE-020 | No handling of source deletions or delistings; stale records live forever | High | Missing capability |
| DE-021 | `health_check()` always returns False | Medium | Confirmed defect |
| DE-022 | Naive and local timestamps written to `timestamptz`; source time not captured | Medium | Confirmed defect |
| DE-023 | `updated_at` not maintained by Core upserts; incremental logic built on it is wrong | Medium | Confirmed defect |
| DE-024 | `PropertyRepository.bulk_upsert` references a non-existent column | Medium | Confirmed defect |
| DE-025 | Enriched-seed `processed` flag never resets; seeds merged twice by two code paths | Medium | Confirmed defect |
| DE-026 | Ingestion runs are not linked to the rows they produced (no lineage) | Medium | Missing capability |
| DE-027 | API is unauthenticated, with a hardcoded JWT secret and fake users | Medium | Confirmed defect |
| DE-028 | Personal data (borrower and owner names, phones) committed to a public repository | High | Confirmed defect |
| DE-029 | Infrastructure secrets and insecure defaults committed | Medium | Confirmed defect |
| DE-030 | Pickled model artifacts loaded without integrity checks; dangling artifact symlink | Medium | Confirmed defect |
| DE-031 | ML labels are circular or leak; ML outputs presented as predictions | High | Confirmed defect |
| DE-032 | ML DAGs and registry are broken end to end | Medium | Confirmed defect |
| DE-033 | API endpoints that 500 or return wrong data; cache never hits | Medium | Confirmed defect |
| DE-034 | Setup script silently drops the whole schema | Medium | Confirmed defect |
| DE-035 | Dead, duplicated and abandoned code | Medium | Improvement |
| DE-036 | Documentation overstates capabilities and describes non-existent schema | Medium | Confirmed defect |
| DE-037 | No metrics, alerting or freshness monitoring | Medium | Missing capability |
| DE-038 | Avoidable memory and network load (full re-downloads, XCom payloads) | Low | Architectural risk |
| DE-039 | Data quality is not enforced: no quarantine, no row-level validation records | High | Missing capability |
| DE-040 | Container images run as root; no `.dockerignore`; dev server in compose | Low | Architectural risk |
| DE-041 | Hardcoded business constants bypass configuration | Low | Improvement |
| DE-042 | Repository hygiene: committed data despite `.gitignore`, empty fixture, stray root files | Low | Improvement |

---

## Critical

### DE-001 — ORM models and Alembic schema diverge; loaders fail on a migrated database
- **Severity:** Critical
- **Classification:** Confirmed defect
- **References:**
  - `src/wholesaler/db/base.py:94-105` (`DataSourceMixin` defines `data_source_timestamp`)
  - `alembic/versions/000000000000_initial_schema.py:65-67, 92-94, 123-125, 151-153`. These lines create `source_system NOT NULL`, `source_id` and `ingested_at`, and no `data_source_timestamp`.
  - `alembic/versions/000000000000_initial_schema.py:37`. The migration creates `properties.coordinates`, which `cd4eec9402a8_.py:197` later drops.
  - The ORM never declared it: `src/wholesaler/db/models.py:132` has a comment claiming a GiST index on it.
- **Evidence:**
  - `alembic check` fails with column add/remove diffs on four tables.
  - R1: `TaxSaleLoader` fails with `UndefinedColumn data_source_timestamp`.
  - Git history: the original migration was deleted in `e9bc7f8` and replaced by `scripts/create_database_tables.py` (`create_all`). `000000000000_initial_schema.py` was hand-written later, in `6154fc0`.
- **Explanation:** There are two sources of truth for the schema. Following the documented path (`make db-upgrade` / `alembic upgrade head`) produces a database the application cannot write to. Only `create_all()` produces a working schema, and that bypasses migrations entirely.
- **Consequences:**
  - No fact table can be loaded on a migrated database.
  - CI (`ci.yml` runs `alembic upgrade head`) would never catch this, because the tests use SQLite `create_all`.
- **Remediation:**
  - Choose the ORM as the source of truth.
  - Squash to one new baseline migration generated from the models and verified with `alembic check`.
  - Add a CI step that runs `alembic upgrade head && alembic check` against PostGIS.
- **Verification:** A CI job on `postgis/postgis` that runs `alembic upgrade head`, `alembic check`, `alembic downgrade base`, then `alembic upgrade head`, followed by the loader integration tests.
- **Effort:** 2–3 h

### DE-002 — Per-record error handling inside one transaction poisons the batch and erases the run record
- **Severity:** Critical
- **Classification:** Confirmed defect
- **References:**
  - Per-record `try/except` with no savepoint, while the session stays shared:
    - `src/wholesaler/etl/loaders.py:155-166, 261-273, 377-389, 496-508, 609-624, 695-746`
    - `src/wholesaler/etl/seed_merger.py` (loop in `merge_seeds`)
    - `dags/daily_transformation_pipeline.py:84-120`
    - `dags/daily_lead_scoring.py:240-255`
  - The run row is created in the same transaction: `src/wholesaler/db/repository.py:739-769`.
  - `get_db_session` rolls back on exception: `src/wholesaler/db/session.py:90-113`.
- **Evidence:**
  - R1: after the first DB error, every later record fails with `InFailedSqlTransaction`, `complete_run` raises, and the whole transaction rolls back.
  - R2: the second lead-score load disappeared along with its `data_ingestion_runs` row (5 runs created, 4 persisted).
- **Explanation:**
  - In PostgreSQL, any statement error aborts the transaction.
  - Catching the Python exception without `session.begin_nested()` (SAVEPOINT) does not recover it.
  - `stats['failed']` therefore counts cascade failures, not bad records.
  - The tracking row that should explain the failure is rolled back together with the data.
- **Consequences:**
  - One malformed record discards an entire batch.
  - Failure counts are meaningless.
  - Operators get no persisted record of failed runs.
  - "partial" success is never observable.
- **Remediation:**
  - Validate records before they reach the database (see DE-039) and quarantine rejects.
  - Write each batch in one transaction that fails as a whole.
  - Record runs in a separate, autonomous transaction or connection.
  - Where per-row tolerance is really needed, use `begin_nested()`.
- **Verification:**
  - Integration test: load a batch containing 1 invalid record.
  - Assert the valid rows are loaded or the whole batch is rejected (by design), the invalid row is in the quarantine table, and the run row persists with `status='failure'` or `'partial'` and correct counts.
- **Effort:** 3–4 h

### DE-003 — Upserts overwrite good values with NULL from partial sources
- **Severity:** Critical
- **Classification:** Confirmed defect
- **References:**
  - `src/wholesaler/db/repository.py:233-237`. `set_` contains every key in the input dict, including `None` values. The same pattern appears at `:352-356`, `:424-428`, `:500-504` and `:581-585`.
  - Callers that pass partial dicts:
    - `src/wholesaler/etl/loaders.py:321-328` (foreclosure → property)
    - `:437-444` (property record → property)
    - `:115-120` (`load_from_enriched`)
    - `:796-834`
- **Evidence:** R2. Loading a foreclosure without coordinates changed an existing property's coordinates from `(28.5463425, -81.5261747)` to `(None, None)`.
- **Explanation:**
  - `properties` is written by at least five code paths with different field coverage.
  - The upsert is last-writer-wins at the column level, and NULL counts as a value.
  - `SeedMerger._update_property_from_seed` (`src/wholesaler/etl/seed_merger.py:175-221`) does the opposite (first-writer-wins). The final state therefore depends on execution order.
- **Consequences:**
  - Silent data loss in the curated entity table.
  - Non-deterministic results across reruns and DAG orderings.
  - Downstream geo features and the map silently lose data.
- **Remediation:**
  - Do not let source loaders write the shared `properties` entity.
  - Build the curated property row in SQL from staging tables with explicit, documented survivorship rules per column: source priority, then recency, with `COALESCE` in a deterministic order.
  - If upserts are kept, use `set_={c: func.coalesce(excluded.c, table.c)}` for nullable attributes.
- **Verification:**
  - Property-based test: load the same sources in every permutation and assert the final curated rows are identical.
  - Specific test: a NULL from a lower-priority source never replaces a non-NULL value.
- **Effort:** 3–5 h, as part of the staging→curated rebuild

### DE-004 — Daily transformation DAG nulls every property's coordinates and discards enrichment
- **Severity:** Critical
- **Classification:** Confirmed defect
- **References:**
  - `dags/daily_transformation_pipeline.py:95-111`. It builds `TaxSaleProperty` without latitude or longitude; Pydantic silently ignores the unknown `situs_address/city/state/zip_code` kwargs.
  - `src/wholesaler/enrichers/geo_enricher.py:148-164`. Records without coordinates get zeroed metrics.
  - `src/wholesaler/etl/loaders.py:115-120`. `load_from_enriched` returns only ids and lat/long.
  - `src/wholesaler/db/repository.py:233-237` (NULL overwrite).
- **Evidence:** R3. Coordinates went from 4 of 5 properties to 0 of 5 after one pass of the DAG's code.
- **Explanation:**
  - The enrichment inputs never carry coordinates, so every output has `latitude=None, longitude=None`.
  - Those values are upserted back into `properties`.
  - The proximity metrics the task exists to compute are never persisted.
- **Consequences:**
  - Each scheduled run destroys location data for every active property.
  - Everything downstream that depends on location is corrupted: the map, geo features and ML features.
- **Remediation:** Delete this DAG. Replace it with a SQL enrichment step that computes violation proximity with PostGIS into a separate table (DE-013).
- **Verification:**
  - Integration test: run the full pipeline twice.
  - Assert no curated coordinate goes from non-NULL to NULL.
  - Add a DQ check that fails the run if the coordinate fill rate drops by more than X% between runs.
- **Effort:** 1 h to remove (rebuild counted under DE-013)

### DE-005 — Scrapers turn source failures into successful empty results
- **Severity:** Critical
- **Classification:** Confirmed defect
- **References:**
  - `src/wholesaler/scrapers/tax_sale_scraper.py:59-76`
  - `src/wholesaler/scrapers/foreclosure_scraper.py:73-90`
  - `src/wholesaler/scrapers/property_scraper.py:126-143, 311-319`
  - `src/wholesaler/enrichment/pipeline.py:122-123` (`property_fetch_failed` is logged and processing continues)
  - None of the scrapers configure a retry or backoff adapter on their `requests.Session`.
- **Evidence:** R4. Both scrapers logged `api_request_failed` and returned `[]` without raising.
- **Explanation:**
  - Network errors, 5xx responses and timeouts are caught and converted into "no data".
  - Callers cannot tell an outage from an empty source.
  - Airflow's `retries=3` never fires, because the task does not fail.
  - The only guard is `validate_ingestion` (`dags/daily_property_ingestion.py:124`), and it fails only if *both* sources return zero.
  - `seed_based_ingestion` has no such guard per source.
  - Validation errors in parsing are also skipped with only a log line (`tax_sale_scraper.py:126-133`).
- **Consequences:**
  - Partial outages produce "successful" runs with missing sources.
  - In `seed_based_ingestion` a missing source means its seeds are absent for the day.
  - Combined with DE-020, absence has no effect at all, so the outage is invisible.
- **Remediation:**
  - Raise typed exceptions (`SourceUnavailable`, `SchemaDrift`).
  - Use `urllib3.Retry` with exponential backoff and `Retry-After` handling.
  - Record per-source row counts and fail if a count is 0, or below a configured fraction of the previous successful run.
- **Verification:**
  - Unit tests with `responses`/`requests-mock` for a 503 sequence, a timeout and malformed JSON. Assert retries, then a raised exception.
  - DAG-level test: the task state is failed.
- **Effort:** 2–3 h

### DE-006 — Lead-score history is written twice per day; scoring DAG fails deterministically and is not rerunnable
- **Severity:** Critical
- **Classification:** Confirmed defect
- **References:**
  - `dags/daily_lead_scoring.py:113-119` (`bulk_load(..., create_history=True)`)
  - `dags/daily_lead_scoring.py:225-262` (`create_history_snapshots` inserts the same `(lead_score_id, date.today())` again)
  - `src/wholesaler/db/models.py:642` (`uq_lead_score_snapshot`)
  - `src/wholesaler/db/repository.py:688-730` (plain INSERT, not an upsert)
- **Evidence:** R2. The second same-day load raised `UniqueViolation uq_lead_score_snapshot` and the whole batch rolled back.
- **Explanation:**
  - The snapshot task always collides with the snapshots the scoring task just created.
  - Any retry or manual rerun on the same calendar day also collides.
  - Snapshot dates come from the wall clock (`date.today()`), not the DAG's data interval, so backfills are impossible.
- **Consequences:**
  - The scoring DAG cannot succeed.
  - `depends_on_past=True` (`:29`) then blocks every later run.
  - Score history is unreliable.
- **Remediation:**
  - Write history once, as `INSERT … ON CONFLICT (lead_score_id, snapshot_date) DO UPDATE`.
  - Key the snapshot on the run's logical date (`data_interval_end`).
  - Remove the duplicate task.
- **Verification:**
  - Run the scoring task twice for the same logical date. Assert one history row per lead with the latest values, and exit 0.
  - Backfill test for two different logical dates.
- **Effort:** 1 h

## High

### DE-007 — ArcGIS queries have no pagination; results silently truncated at the server cap
- **Severity:** High
- **Classification:** Suspected defect (the network was blocked, so it could not be executed)
- **References:**
  - `src/wholesaler/scrapers/tax_sale_scraper.py:51-57`
  - `src/wholesaler/scrapers/foreclosure_scraper.py:59-71`
  - `src/wholesaler/scrapers/property_scraper.py:83-125`
  - None of them send `resultOffset` or check `exceededTransferLimit`.
- **Explanation:**
  - ArcGIS FeatureServer and MapServer layers enforce `maxRecordCount`, commonly 1,000–2,000. Responses at the cap set `exceededTransferLimit: true`.
  - The scrapers issue one request and treat the response as complete.
  - The Socrata scraper does paginate (`code_violation_scraper.py:85-105`). The inconsistency shows that pagination was simply missed for ArcGIS.
- **Consequences:** Silent loss of every record beyond the cap. With the default ordering by date descending, the oldest records are the ones lost.
- **Remediation:**
  - Paginate with `resultOffset` and `resultRecordCount` until `exceededTransferLimit` is false.
  - Order by object ID for stable paging.
  - Record the expected count via `returnCountOnly=true` and reconcile it against the fetched count.
- **Verification:** A unit test with a fake server that returns 3 pages and `exceededTransferLimit` set. Assert all rows are fetched and the count reconciles.
- **Effort:** 2 h

### DE-008 — No raw/landing layer; source provenance is not preserved
- **Severity:** High
- **Classification:** Missing capability
- **References:**
  - Raw responses are only written to `data/processed/seeds.json` and `enriched_seeds.parquet`, both overwritten each run (`dags/seed_based_ingestion.py:46-48, 70, 128-130`).
  - The `raw_data` JSONB columns hold re-serialized Pydantic models, not the source payload (`src/wholesaler/etl/loaders.py:225, 341, 460`).
  - `source_system` and `source_id` exist only in the migrations, not in the ORM (DE-001).
- **Explanation:**
  - Nothing can be replayed.
  - Nothing can be audited: which source response produced a row.
  - No row can be traced to the run that produced it.
- **Consequences:**
  - Transformation bugs cannot be fixed by reprocessing; the data must be re-scraped, and the sources may have changed by then.
  - No historical backfill.
  - Little to discuss in an interview about lineage.
- **Remediation:**
  - Add append-only `raw.<source>_records` tables. Columns: `run_id`, `source`, `fetched_at`, `source_record_id`, `payload jsonb`, `payload_sha256`, with a unique key on `(source, source_record_id, payload_sha256)`.
  - Build all downstream tables from raw.
- **Verification:**
  - Test: ingest the same fixture twice; the raw row count is unchanged.
  - Test: ingest a changed record; a new version row is added.
  - Rebuild the curated tables from raw alone and assert they equal the pipeline output.
- **Effort:** 4–5 h

### DE-009 — Intermediate files at fixed paths; overlapping runs and backfills clobber each other
- **Severity:** High
- **Classification:** Confirmed defect
- **References:**
  - `dags/seed_based_ingestion.py:46-48`, which hard-codes `data/processed/seeds.json` and `enriched_seeds.parquet`. They are written at `:70, :130` and read at `:105, :167`.
  - `dags/ml_feature_materialization.py:79`.
- **Explanation:**
  - Files are not scoped by `run_id` or logical date.
  - Two overlapping runs, or a manual trigger during a scheduled run, read each other's files.
  - Under CeleryExecutor (compose) the tasks may run on different workers. The file then exists only if the project directory is shared. It is bind-mounted in compose, but this is an undocumented coupling.
- **Consequences:**
  - Cross-run contamination.
  - Backfills are impossible.
  - The output of a failed run can be consumed by the next run.
- **Remediation:**
  - Stage in the database (raw/staging tables keyed by `run_id`), or in paths templated with `{{ ds }}/{{ run_id }}`.
  - Set `max_active_runs=1`.
- **Verification:** Trigger two runs with different logical dates and assert their staging partitions are disjoint and their outputs are deterministic.
- **Effort:** 1–2 h, folded into DE-008

### DE-010 — ExternalTaskSensors are misaligned with their upstream schedules
- **Severity:** High
- **Classification:** Confirmed defect (static, from Airflow sensor semantics)
- **References:**

  | DAG | Schedule | Waits on | Upstream schedule |
  |---|---|---|---|
  | `dags/daily_transformation_pipeline.py:219, 226-232` | 03:00 | `daily_property_ingestion` | 02:00 |
  | `dags/daily_lead_scoring.py:343, 350-356` | 04:00 | transformation | 03:00 |
  | `dags/ml_feature_materialization.py:231, 238-244` | 05:00 | scoring | 04:00 |
  | `dags/tier_a_alert_notifications.py:260, 267-273` | 05:00 | scoring | 04:00 |

  None of the sensors sets `execution_delta` or `execution_date_fn`.
- **Explanation:**
  - Without a delta, `ExternalTaskSensor` looks for an upstream run with the *same logical date*.
  - The upstream runs have logical dates one hour earlier, so the sensors never succeed and time out after 3600 s.
  - With `depends_on_past=True` (transformation `:24`, scoring `:29`, alerts `:26`), a failure blocks all later runs.
- **Consequences:** The chain past ingestion never runs on schedule.
- **Remediation:** Collapse the chain into one DAG with explicit task dependencies (see the target architecture). If separate DAGs are truly needed, use Datasets/Assets or `execution_delta`.
- **Verification:** `dag.test()` / `airflow dags test` for one logical date runs end to end, and an integration test asserts the task order.
- **Effort:** included in the DAG rewrite (2–3 h)

### DE-011 — Two competing ingestion pipelines write the same tables with opposite merge semantics
- **Severity:** High
- **Classification:** Architectural risk
- **References:**
  - Path A: `dags/daily_property_ingestion.py` (02:00) → `daily_transformation_pipeline.py` (03:00) → `daily_lead_scoring.py` (04:00). It uses `TaxSaleLoader`/`ForeclosureLoader` (last-writer-wins) and `LeadScorer.score_lead`.
  - Path B: `dags/seed_based_ingestion.py` (03:00). It uses `EnrichedSeedLoader._materialize_property_records` (last-writer-wins) and then `SeedMerger` (fill-nulls-only), and scores with `LeadScorer.score_seed_based_lead`.
  - Both write `properties`, `tax_sales`, `foreclosures` and `lead_scores`.
- **Explanation:**
  - The two paths run concurrently at 03:00, with no lock and with different scoring functions.
  - Whichever writes `lead_scores` last wins.
  - The README describes only path B as "the" pipeline.
- **Consequences:** Non-deterministic curated state. The system cannot be explained or defended in an interview.
- **Remediation:** Keep one path, B's raw→enrich→load shape rebuilt on DB staging, and delete path A's DAGs.
- **Verification:** One DAG in the DagBag writes each curated table. An integration test asserts single ownership of each table.
- **Effort:** 1 h of deletion, plus the rebuild in the plan

### DE-012 — Compose Airflow cannot import or run project code
- **Severity:** High
- **Classification:** Suspected defect (high confidence; not executed because no Docker daemon)
- **References:**
  - `docker-compose.yml:40-168`. It uses the stock `apache/airflow:2.10.4-python3.11` image, with no custom image and no `_PIP_ADDITIONAL_REQUIREMENTS`, and does not put the project on `PYTHONPATH`. The project is mounted at `/opt/airflow/project`, but the DAGs import `src.wholesaler…`.
  - `dags/data_quality_checks.py:12` and `dags/tier_a_alert_notifications.py:13` import `dags.utils…`, which needs `/opt/airflow` on `sys.path`, not `/opt/airflow/dags`.
- **Explanation:**
  - The project needs `structlog`, `pydantic-settings`, `geoalchemy2`, `sodapy` and `pyproj`, none of which are in the stock image.
  - The project uses SQLAlchemy 2.0 APIs (`DeclarativeBase`, `Mapped`, `mapped_column` in `src/wholesaler/db/base.py` and `models.py`). Airflow 2.x's published dependencies constrain SQLAlchemy to below 2.0. The project and Airflow 2.10 therefore cannot share one interpreter without a separate virtualenv (`PythonVirtualenvOperator`/`ExternalPythonOperator`) or a containerised task.
  - The DAG tests pass only because they run outside Airflow's runtime constraints.
- **Consequences:** The orchestration layer advertised in the README almost certainly fails at DAG import inside compose.
- **Remediation:**
  - Build a custom Airflow image from the official constraints file. Either use Airflow 3.x (which supports SQLAlchemy 2), or run project code in an isolated venv via `ExternalPythonOperator`.
  - Install the project as a package (`pip install -e .` with `pyproject.toml`).
  - Use LocalExecutor; drop Celery and Redis.
- **Verification:** A CI job that builds the image and runs `airflow dags list-import-errors` (expect empty) and `airflow dags test wholesale_pipeline <date>` against PostGIS.
- **Effort:** 3–4 h

### DE-013 — PostGIS installed but no spatial query exists; proximity is an O(P×V) Python loop
- **Severity:** High
- **Classification:** Architectural risk
- **References:**
  - `src/wholesaler/db/utils.py:9` imports `ST_DWithin`/`ST_Distance` and never uses them.
  - `properties` has no geometry column (`models.py:66-76`). The migration's column was dropped (`cd4eec9402a8_.py:197`).
  - `code_violations.coordinates` (`models.py:415`) has a GiST index, but nothing ever writes the table (no `CodeViolation(` construction or insert outside the model definition).
  - Proximity is computed by `iterrows()` over every violation for every property, using haversine in pure Python (`src/wholesaler/enrichers/geo_enricher.py:212-219`).
- **Explanation:**
  - The README's spatial claims are not backed by code.
  - Complexity is O(properties × violations) per run, in Python, with no spatial index.
  - Coordinates are stored as `Numeric(10,7)` rather than geometry/geography, so spatial validity cannot be enforced.
- **Consequences:**
  - The project's most promising differentiator is absent.
  - Performance degrades linearly with violation volume (40k+ per the README).
- **Remediation:**
  - Load violations into `staging.code_violations` with `geom geometry(Point, 4326)` and a GiST index.
  - Add `properties.geom`.
  - Compute proximity in SQL: `ST_DWithin(p.geom::geography, v.geom::geography, 402.336)` with `LATERAL` for the nearest distance, or project to EPSG:2881 and use planar `ST_DWithin` in feet.
  - Benchmark the Python loop against SQL with and without the index, on a fixed synthetic dataset.
- **Verification:**
  - Correctness test against hand-computed distances for known Orlando points: boundary just inside or outside 0.25 mi, and a point across the dateline is not applicable here.
  - `EXPLAIN ANALYZE` showing an index scan.
  - A reproducible benchmark script with its results committed.
- **Effort:** 4–6 h

### DE-014 — Data-quality DAG queries a non-existent column and can never fail the pipeline
- **Severity:** High
- **Classification:** Confirmed defect
- **References:**
  - `dags/data_quality_checks.py:225-230` queries `properties.location`, which does not exist in the models or migrations.
  - No check in the file raises on a threshold breach. The results are only logged and sent to Slack.
  - `email_on_failure: False` in every DAG.
- **Explanation:** The DQ DAG runs after everything else and only reports. A failing quality check cannot stop bad data reaching consumers.
- **Consequences:**
  - The `check_postgis` task errors every run.
  - No data-quality guarantee exists.
- **Remediation:**
  - Move checks into the pipeline between staging and publish, as blocking assertions: row counts versus the previous run, NOT NULL rates, referential integrity, coordinate bounds, uniqueness.
  - Publish to curated only when they pass.
- **Verification:** Tests that inject a violation (for example, a duplicate parcel in staging) and assert the publish step fails and curated stays unchanged.
- **Effort:** 3 h

### DE-015 — Address-based dedup soft-deletes distinct parcels irreversibly
- **Severity:** High
- **Classification:** Suspected defect
- **References:**
  - `dags/daily_transformation_pipeline.py:146-171`
  - `src/wholesaler/pipelines/deduplication.py:199-204`, which groups on `situs_address.upper().strip()`
- **Explanation:**
  - Different parcels can share a situs string: condo units without a unit number, multi-parcel lots, and the unnormalized code-violation `derived_address`.
  - The "primary" parcel is simply `dup_list[0]`, which depends on query order.
  - The rest are soft-deleted, and no code path ever sets `is_active=True` again: the upserts never include `is_active`, and `SeedMerger` sets it only on create.
  - Parcel ID is already the primary key, so address dedup addresses no real duplication.
- **Consequences:** Legitimate properties silently disappear from scoring and the API, permanently.
- **Remediation:**
  - Remove address-based soft deletion.
  - Entity resolution should map source records to parcel IDs; addresses are a fallback match key, recorded in a crosswalk table with a match method and confidence.
- **Verification:** Fixture with two parcels at the same street address but different units. Assert both remain active.
- **Effort:** 1 h to remove; 3 h for a crosswalk (60 h scenario)

### DE-016 — Code-violation seeds have no parcel key; most are dropped; synthetic market values injected
- **Severity:** High
- **Classification:** Confirmed defect
- **References:**
  - `src/wholesaler/ingestion/pipeline.py:88` uses `row.get("parcel_id")`. The Socrata dataset is joined by proximity elsewhere precisely because the parcel systems are incompatible (`geo_enricher.py:1-5`, `README.md` "Data Sources").
  - `src/wholesaler/etl/loaders.py:701-720` counts these rows as `failed`.
  - The author's own report: "**Failed**: 35,795 (missing parcel_id - expected for unmatchable records)" (`docs/summaries/PHASE3.5_VALIDATION_REPORT.md:55`).
  - `src/wholesaler/enrichment/pipeline.py:246-251` sets `total_mkt = assessed × 1.1`.
  - `src/wholesaler/scoring/profitability_scorer.py` uses `assessed_val × 1.25` and acquisition = `0.5 × ARV`.
- **Explanation:**
  - Expected unmatchable records are mixed with real failures in one counter.
  - Invented values are written into fields named after authoritative ones (`total_mkt`), with no flag marking them as derived.
- **Consequences:**
  - Run status is permanently `partial`, so real failures are hidden.
  - Downstream consumers cannot tell assessor data from estimates.
- **Remediation:**
  - Resolve violations to parcels spatially (point-in-parcel, or nearest parcel within N m) in SQL, and record the match method.
  - Route the rest to a typed `unmatched` outcome, not `failed`.
  - Never write derived estimates into source-named columns; use a `derived_*` column with a method tag.
- **Verification:** Reconciliation report: `raw = matched + unmatched + rejected`, per source and run. Test that no derived value appears in `total_mkt`.
- **Effort:** 3–4 h

### DE-017 — Tests run on SQLite; 28 fail; CI has never executed
- **Severity:** High
- **Classification:** Confirmed defect
- **References:**
  - `tests/wholesaler/db/test_repository.py:24`, `test_models.py:33`, `test_utils.py:19`, `tests/wholesaler/etl/test_loaders.py:24`, `test_seed_components.py:30`, `tests/wholesaler/services/test_priority_leads.py:20` (`sqlite:///:memory:`).
  - `src/wholesaler/db/base.py:118-129` mutates the global metadata's column types for SQLite, which leaks into any later PostgreSQL use in the same process.
  - SQLite-specific branches in production code: `loaders.py:929-936`, `repository.py:901-903`.
  - The GitHub Actions API returns `total_count: 0` runs.
  - 5 tests call live third-party APIs (`*Integration::test_fetch_real_*`).
  - ML tests mock artifacts in a shape that hides the real feature mismatch (`tests/ml/test_models.py:18,38`).
- **Explanation:**
  - Every defect in DE-001 to DE-006 passed through the suite unnoticed, because it never touches the real database dialect, the migrations or the DAG task bodies.
  - Production code was bent to accommodate the test database.
- **Consequences:** The test suite provides little assurance, and the failing tests show it is not run.
- **Remediation:**
  - Use `pytest-postgresql` (already in requirements) or testcontainers with PostGIS. Build the schema with Alembic, not `create_all`.
  - Delete the SQLite shims.
  - Mark live-network tests `@pytest.mark.live` and exclude them by default.
  - Make CI required on `main`.
- **Verification:** CI is green on a PR. Coverage of `etl/`, `db/` and the DAG task callables comes from Postgres-backed tests.
- **Effort:** 4–6 h

### DE-018 — Migration chain is not reversible and was reconstructed after the fact
- **Severity:** High
- **Classification:** Confirmed defect
- **References:**
  - `alembic/versions/cd4eec9402a8_.py:202` references `geoalchemy2` without importing it, so `alembic downgrade -1` raises `NameError`.
  - The migration is autogenerated with the message "empty message" and has commented-out drops of PostGIS system tables (`:24-26`).
  - The downgrade drops indexes the upgrade never created (`:203-205`).
  - `5945bc7854d8_add_seed_support.py:10-11` has an empty "Revises:" docstring.
  - `000000000000` was added after later revisions (`git log -- alembic/`).
- **Consequences:**
  - No safe rollback.
  - The migration history does not describe how the schema evolved.
- **Remediation:** Squash to one verified baseline (DE-001) and require an upgrade/downgrade round-trip in CI.
- **Verification:** CI round-trip, as in DE-001.
- **Effort:** included in DE-001

### DE-019 — Unpinned dependencies and inconsistent Python/Airflow versions
- **Severity:** High
- **Classification:** Confirmed defect
- **References:**
  - `requirements.txt` and `environment.yml` use only `>=` bounds.
  - Python 3.13: `Dockerfile.api:1`, `Dockerfile.dashboard:1`, README "Python 3.13+".
  - Python 3.11: `ci.yml:12`, `environment.yml:6`, the Airflow image.
  - Airflow 2.10.4 in compose, but a fresh install resolves Airflow 3.4.0, pandas 3.1, SQLAlchemy 2.1 and numpy 2.4 (see `VERIFICATION.md`).
  - The ML artifacts were pickled with scikit-learn 1.7.2.
  - `apache-airflow` is installed into the API and dashboard images (`requirements.txt:26`).
  - There is no lock file and no `pyproject.toml`; imports rely on `sys.path` hacks and `src.` prefixes.
- **Consequences:**
  - Builds are not reproducible.
  - Pickles break across sklearn versions.
  - The API and dashboard images carry hundreds of MB of unused dependencies.
- **Remediation:**
  - Add a `pyproject.toml` with dependency groups (core, orchestration, dev).
  - Lock with `uv lock` or `pip-tools`.
  - Pin one Python version everywhere.
  - Install Airflow only in the Airflow image, using the official constraints.
- **Verification:** `uv sync --frozen` in CI, and image builds from the lock.
- **Effort:** 2 h

### DE-020 — No handling of source deletions or delistings; stale records live forever
- **Severity:** High
- **Classification:** Missing capability
- **References:**
  - Every load path is upsert-only (`repository.py`).
  - `properties.seed_type` only ever accumulates values (`loaders.py:912-926`, `seed_merger.py:189-199`).
  - Nothing sets `is_active=False` when a parcel leaves the tax-sale or foreclosure list, and no `valid_from`/`valid_to` columns exist.
- **Explanation:**
  - Tax-sale and foreclosure lists are snapshots of current state.
  - A parcel that was sold, redeemed or dismissed simply disappears from the source.
  - The pipeline keeps it flagged as distressed indefinitely, and keeps scoring it.
- **Consequences:**
  - Curated data drifts further from reality every day.
  - Lead tiers are inflated by stale events.
- **Remediation:**
  - For snapshot sources, compute per-run diffs against the previous snapshot.
  - Maintain `first_seen_run`, `last_seen_run` and `is_current`, or SCD2 `valid_from`/`valid_to`, in staging/curated.
  - Score only current events.
- **Verification:** Fixture with run 1 = {A, B} and run 2 = {A}. Assert B is marked not current with `last_seen_run = 1`, and the history is preserved.
- **Effort:** 2–3 h

### DE-028 — Personal data (borrower and owner names, phones) committed to a public repository
- **Severity:** High
- **Classification:** Confirmed defect
- **References:**
  - `data/test/foreclosures.json` (100 records with `borrowers_name`, `trustee_name`; some `lender_phone`)
  - `data/test_foreclosures.json` (20)
  - `data/test/properties.json` (91 with `owner_name`)
  - The repository is public (`gh api repos/carlmarco/wholesale` reports `private: false`).
  - `.gitignore` claims `data/` is ignored, but these files are tracked.
- **Explanation:**
  - These are public records, but naming individuals in foreclosure on GitHub is a reputational and ethical risk.
  - It is exactly what a hiring manager may notice first.
  - The `borrowers_name` column is also exposed by the unauthenticated API (DE-027).
- **Remediation:**
  - Replace the fixtures with synthetic or pseudonymised data. Hash or drop name fields at ingestion; they are not needed for any downstream feature.
  - Purge them from history (`git filter-repo`). This is an owner decision.
- **Verification:**
  - `git log --all -S` for the removed fields returns nothing.
  - A CI grep guard blocks name fields in committed fixtures.
- **Effort:** 1–2 h

### DE-031 — ML labels are circular or leak; ML outputs presented as predictions
- **Severity:** High (credibility)
- **Classification:** Confirmed defect
- **References:**
  - Distress label = `seed_type_tax_sale | seed_type_foreclosure`, and both are left among the features (`src/wholesaler/ml/training/train_distress_classifier.py:70-72, 90-99`).
  - Sale-probability target is a hand formula over the features plus unseeded noise (`train_sale_probability.py:65-111`).
  - Lead-model label is `tier == "A"` from the heuristic scorer, and its predictions are blended back into the score (`feature_builder.py:228`, `scoring/lead_scoring.py:95-102`).
  - The "ARV" model target is the assessor's `total_mkt`, trained on 74 rows with R² 0.07, and its features include surrogate `id` columns.
  - Calibration is fitted and evaluated on the same validation set (`train_distress_classifier.py:163-175`).
  - Random splits only; no temporal split.
- **Explanation:** No real outcome labels exist, so the models can only re-learn the heuristics.
- **Consequences:** A competent reviewer will dismiss the whole project over this.
- **Remediation:**
  - Remove the training and inference stacks.
  - Keep, at most, a point-in-time feature table as a consumer of curated data, and state plainly that no outcome labels exist.
- **Verification:** No module under `ml/` imports a model artifact. Docs make no predictive claims.
- **Effort:** 1–2 h (deletion)

### DE-039 — Data quality is not enforced: no quarantine, no row-level validation records
- **Severity:** High
- **Classification:** Missing capability
- **References:**
  - Pydantic validation failures are logged and dropped (`tax_sale_scraper.py:126-133`, `foreclosure_scraper.py:154-160`, `property_scraper.py:196-202`).
  - Loader exceptions are logged and counted (DE-002).
  - Only database CHECKs exist: lat/long range, year ≥ 1800, score range, tier.
  - No assertion that coordinates fall inside Orange County.
  - No `sale_date` type coercion: it is stored from the string `"12/18/2025"` and relies on PostgreSQL's `DateStyle` (`loaders.py:221`).
- **Remediation:**
  - Add a `quarantine` table (`run_id`, `source`, `source_record_id`, `stage`, `rule`, `payload`).
  - Use explicit parsers for dates and numbers.
  - Add domain checks (Orange County bbox, positive monetary amounts, parcel ID format `^\d{15}$` after normalization).
  - Add reconciliation counts per stage.
- **Verification:** A fixture with one bad record per rule. Assert it is quarantined with the rule name and the reconciliation equation holds.
- **Effort:** 3 h

## Medium

### DE-021 — `health_check()` always returns False
- **Severity:** Medium
- **Classification:** Confirmed defect
- **References:** `src/wholesaler/db/session.py:141` calls `session.execute("SELECT 1")` without `text()`.
- **Evidence:** In R1, `health_check()` returned False against a healthy database.
- **Remediation:** Use `text("SELECT 1")` and add a test against Postgres.
- **Effort:** 0.25 h

### DE-022 — Naive and local timestamps written to `timestamptz`; source time not captured
- **Severity:** Medium
- **Classification:** Confirmed defect
- **References:**
  - `datetime.now()`: `loaders.py:226, 342, 461, 565`; `repository.py:757, 981`
  - `datetime.utcnow()`: `loaders.py:855`; `dags/seed_based_ingestion.py:301`; `seed_models.py:16`
  - `datetime.fromtimestamp(ms/1000)` uses the host's local time zone for ArcGIS epoch dates (`foreclosure_scraper.py:188`)
  - `data_source_timestamp` is load time, not source time
- **Explanation:**
  - Naive datetimes are interpreted in the DB session time zone, so `now()` and `utcnow()` values disagree by the UTC offset.
  - Comparisons such as `LeadScore.scored_at < Property.updated_at` (`seed_based_ingestion.py:258`) are skewed.
  - On a non-UTC host, auction dates stored as UTC midnight shift to the previous day.
- **Remediation:** Use `datetime.now(timezone.utc)` everywhere, and `datetime.fromtimestamp(ms/1000, tz=timezone.utc).date()`. Store the source's last-edited time when the API provides it.
- **Verification:** Run the tests with `TZ=America/New_York` and assert identical dates.
- **Effort:** 1 h

### DE-023 — `updated_at` not maintained by Core upserts; incremental logic built on it is wrong
- **Severity:** Medium
- **Classification:** Confirmed defect
- **References:**
  - `src/wholesaler/db/base.py:43-49` declares `onupdate=func.now()`. That is applied only to ORM flushes, not to `insert().on_conflict_do_update(set_=…)` (`repository.py:233-237` and others).
  - `bulk_upsert` sets it explicitly (`:271`); the other upserts do not.
  - The seed scoring query relies on it (`dags/seed_based_ingestion.py:257-259`).
- **Evidence:** In R2, `updated_at` was unchanged after a rerun.
- **Remediation:** Include `updated_at=func.now()` in every `set_`, or use a DB trigger. Better, derive change detection from a payload hash (DE-008).
- **Effort:** 0.5 h

### DE-024 — `PropertyRepository.bulk_upsert` references a non-existent column
- **Severity:** Medium
- **Classification:** Confirmed defect
- **References:** `src/wholesaler/db/repository.py:268` uses `stmt.excluded.coordinates`, but `Property` has no `coordinates` attribute.
- **Evidence:** R2 raised `AttributeError: coordinates`; `test_loaders.py::TestPropertyLoader::test_bulk_load` fails.
- **Remediation:** Remove it. This is dead after the staging rebuild in any case.
- **Effort:** 0.25 h

### DE-025 — Enriched-seed `processed` flag never resets; seeds merged twice by two code paths
- **Severity:** Medium
- **Classification:** Confirmed defect
- **References:**
  - `repository.py:913-921`: the upsert's `set_` omits `processed`.
  - `loaders.py:737` materializes properties immediately on load.
  - `SeedMerger.merge_seeds` (`seed_merger.py:41-127`) then merges the same seeds again with different semantics.
- **Explanation:** Once processed, an updated seed is never re-merged by `SeedMerger`. Meanwhile the loader has already overwritten the same data with last-writer-wins semantics.
- **Remediation:** Delete one of the two paths (target: SQL publish from staging).
- **Effort:** included in the rebuild

### DE-026 — Ingestion runs are not linked to the rows they produced (no lineage)
- **Severity:** Medium
- **Classification:** Missing capability
- **References:** `DataIngestionRun` (`models.py:722-799`) has no foreign key from any data table. Its counts are approximations: "Simplified - can't easily distinguish" (`loaders.py:170, 266, 735`).
- **Remediation:**
  - Add `run_id` to the raw and staging tables.
  - Record the airflow `dag_run_id`, logical date and per-stage counts in a `pipeline_runs` / `pipeline_run_steps` pair.
  - Get exact insert/update counts from `RETURNING (xmax = 0) AS inserted`.
- **Effort:** 2 h

### DE-027 — API is unauthenticated, with a hardcoded JWT secret and fake users
- **Severity:** Medium (demo-only exposure; High if deployed)
- **Classification:** Confirmed defect
- **References:**
  - `src/wholesaler/api/auth.py:14` (hardcoded `SECRET_KEY`)
  - `auth.py:51-66` (in-memory `fake_users_db` with the FastAPI-docs hash for "secret")
  - No data router depends on `get_current_user`; only `routers/auth.py:52,66` does.
  - `borrowers_name` is returned by `leads.py` (around `:383`).
  - Exception text leaks to clients (`leads.py:237, 274`; `main.py:57`).
- **Remediation:** For the portfolio, remove auth entirely and document the API as a read-only local demo over synthetic data. Do not keep auth code that looks real but protects nothing.
- **Effort:** 0.5 h

### DE-029 — Infrastructure secrets and insecure defaults committed
- **Severity:** Medium
- **Classification:** Confirmed defect
- **References:**
  - Fernet key: `docker-compose.yml:53, 87, 118, 147`
  - Webserver secret: `:56`
  - `admin/admin`: `:152, 168`
  - `POSTGRES_HOST_AUTH_METHOD: trust` with 5432 published on all interfaces: `:11-13`
  - Redis published without auth: `:29-30`
  - DB credentials defaulted in `config/settings.py:45, 55`
  - `.devcontainer/devcontainer.json:20` disables CORS and XSRF
- **Explanation:** Fine for a laptop demo, but `trust` plus a published port means anyone on the LAN can access the database. Hardcoded Fernet keys also make encrypted Airflow connections decryptable by anyone with the repository.
- **Remediation:**
  - Use `.env`-driven values with no secret defaults.
  - Bind ports to `127.0.0.1`.
  - Drop `trust`.
  - Generate the Fernet key at init.
- **Effort:** 0.5 h

### DE-030 — Pickled model artifacts loaded without integrity checks; dangling artifact symlink
- **Severity:** Medium
- **Classification:** Confirmed defect
- **References:**
  - `joblib.load` at `src/wholesaler/ml/models.py:63`, `ml/inference/hybrid_ml_scorer.py:74, 89`, `models/anomaly_detector.py:61`, `models/clusterer.py:55`
  - Committed `models/*.joblib`, with byte-identical duplicates
  - `models/lead_model.joblib` points to the missing `lead_model_20251108_170930.joblib`
  - `training_metrics_20251108_170930.json` reports `success`, because `scripts/train_models.sh:73` pipes into `tee` with `set -e` but no `pipefail`
- **Remediation:** Remove the artifacts and the loaders (DE-031). If any model returns, store a SHA-256 in the registry, verify it before load, and never commit pickles.
- **Effort:** 0.5 h

### DE-032 — ML DAGs and registry are broken end to end
- **Severity:** Medium
- **Classification:** Confirmed defect
- **References:**
  - `dags/ml_model_training.py:199-204` calls `register_model` without the required `training_date` (`model_registry.py:52`), which raises a TypeError.
  - `cleanup_old_versions(keep_versions=5)` uses the wrong keyword; the parameter is `keep_count` (`:231`).
  - `dags/ml_feature_materialization.py:79` passes a directory to `to_parquet`.
  - `feature_store.py:327-363` does plain inserts into a table whose migration has a unique parcel constraint, so every run after the first fails.
  - Sensor misalignment as in DE-010.
- **Remediation:** Delete both DAGs (DE-031).
- **Effort:** 0.25 h

### DE-033 — API endpoints that 500 or return wrong data; cache never hits
- **Severity:** Medium
- **Classification:** Confirmed defect
- **References:**
  - `routers/analysis.py:139` reads `tax_sale.opening_bid`, a non-existent attribute (500).
  - The `/leads/{id}/history` response schema requires columns `lead_score_history` lacks (`schemas.py:119-127` vs `models.py:597-635`).
  - `scoring_reasons` vs `reasons` (`schemas.py:77`), so the field is always empty.
  - N+1 lazy loads in `leads.py:174-188` and `predictions.py:175-224`.
  - `api/cache.py:66-67` keys include `str(Session)`, which contains a memory address, so the cache never hits.
  - `invalidate_cache` is never called, and `KEYS` is used.
  - Synchronous DB calls inside `async def` handlers.
  - No API tests.
- **Remediation:** Shrink the API to 3–4 read-only endpoints over curated views, with contract tests. Delete the cache.
- **Effort:** 2–3 h (30 h scenario), or remove the API (10 h scenario)

### DE-034 — Setup script silently drops the whole schema
- **Severity:** Medium
- **Classification:** Confirmed defect
- **References:** `scripts/create_database_tables.py:42-55`. If any table exists, it runs `DROP SCHEMA public CASCADE` with no prompt or flag. `make db-reset` and other targets may call related scripts.
- **Remediation:** Delete the script; Alembic is the only schema path. Any reset tool must require `--yes` and refuse when `ENVIRONMENT != development`.
- **Effort:** 0.25 h

### DE-035 — Dead, duplicated and abandoned code
- **Severity:** Medium
- **Classification:** Improvement
- **References:**
  - `src/data_ingestion/` (699 lines, marked deprecated but still tested by `tests/data_ingestion/*`)
  - `UPDATED_PROFITABILITY_SCORER.py` (513 lines at the repository root)
  - `src/wholesaler/graph/` (no importers; `networkx` is not in the requirements)
  - Four parallel ML stacks (see the ML notes in `CURRENT_ARCHITECTURE.md`)
  - `src/wholesaler/monitoring/data_quality.py` (25 lines, unused by the DAGs)
  - Two enricher packages (`enrichers/` and `enrichment/`)
  - Frontend dead code: Lead Detail's hybrid block, `render_pagination_controls`
  - 24 scripts, several `debug_*`
- **Remediation:** Delete. A smaller codebase is easier to defend.
- **Effort:** 1 h

### DE-036 — Documentation overstates capabilities and describes non-existent schema
- **Severity:** Medium
- **Classification:** Confirmed defect
- **References:**
  - `README.md:3` ("Production-grade"), `:44` ("115+ passing"), `:197` ("guaranteed profitable")
  - `docs/` is 12,219 lines, about half the size of the codebase, across 38 files: phase plans, "executive summaries", business projections such as "Deals/month: 10+ (100% improvement)" (`docs/summaries/EXECUTIVE_SUMMARY.md:165`)
  - `.github/copilot-instructions.md`
  - README project tree lists files that do not match the code (e.g. `data/raw`, `data/features`)
- **Explanation:**
  - Volume and superlatives signal generated documentation.
  - Reviewers check claims; each false one costs more credibility than the true ones earn.
- **Remediation:**
  - Replace with one README: purpose, architecture diagram, how to run (one command), data contracts, guarantees and their tests, known limitations.
  - Plus an `ADR/` folder with 4–6 short decision records.
  - Delete the phase, summary and profitability docs.
- **Effort:** 2–3 h

### DE-037 — No metrics, alerting or freshness monitoring
- **Severity:** Medium
- **Classification:** Missing capability
- **References:**
  - `email_on_failure: False` in all DAGs.
  - There are no `on_failure_callback`s; Slack is wired only to Tier-A alerts and the DQ report.
  - No source freshness check (e.g. "tax-sale list not refreshed for more than N days").
  - structlog output is not correlated with run IDs.
- **Remediation:**
  - Bind `run_id`/`dag_run_id` into the structlog context.
  - Add `pipeline_run_steps` counts plus a freshness view.
  - Add a single `on_failure_callback` that logs or posts.
  - Add a `make report` that prints the last N runs with counts and reconciliation.
- **Effort:** 2 h

## Low

### DE-038 — Avoidable memory and network load
- **Severity:** Low
- **Classification:** Architectural risk
- **References:**
  - `UnifiedEnrichmentPipeline.__init__` downloads 50,000 violations from Socrata (`enrichment/pipeline.py:38`), on top of the seed collection download and a separate CSV of violations for geo (`seed_based_ingestion.py:130`). These are three representations of one source.
  - `GeoPropertyEnricher` loads the full CSV into pandas (`geo_enricher.py:52`).
  - DAGs push full parcel-ID lists through XCom (`daily_lead_scoring.py:57`, `daily_transformation_pipeline.py:57`).
  - `get_all(limit=100000)` (`daily_lead_scoring.py:240`).
- **Remediation:** One violations ingest into raw/staging. Process set-based in SQL. Pass only `run_id` through XCom.
- **Effort:** included in the rebuild

### DE-040 — Container images run as root; no `.dockerignore`; dev server in compose
- **Severity:** Low
- **Classification:** Architectural risk
- **References:** `Dockerfile.api`, `Dockerfile.dashboard` (`COPY . .` bakes `.env`, `.git` and `data/` into the image); `docker-compose.yml:197` (`--reload` with a source bind mount).
- **Effort:** 0.5 h

### DE-041 — Hardcoded business constants bypass configuration
- **Severity:** Low
- **Classification:** Improvement
- **References:**
  - `scoring/profitability_scorer.py` hardcodes `MIN_PROFIT_THRESHOLD = 15000.0` and ignores `settings.profitability_min_profit` (`config/settings.py:95`), which it imports.
  - The haversine Earth radius is 3,956 mi (`utils/geo_utils.py`); the mean radius is 3,958.8, about a 0.07% error, so this is negligible.
- **Effort:** 0.25 h

### DE-042 — Repository hygiene
- **Severity:** Low
- **Classification:** Improvement
- **References:**
  - `data/test/code_violations.json` is 0 bytes.
  - `data/validation_results.json` and `models/` are committed despite `.gitignore`.
  - `packages.txt` is empty.
  - Two init SQL files with overlapping content (`init-db/01-enable-postgis.sql`, `01-init-postgis.sql`).
  - `postgis_topology` is enabled but unused.
  - Commit messages such as "Fixed oopsie" and "this will work now".
- **Effort:** 0.5 h
