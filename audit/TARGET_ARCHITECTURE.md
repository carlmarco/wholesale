# Target Architecture

## 1. Goal and framing

The target is a small, correct, reproducible geospatial data platform. It ingests four heterogeneous public sources about Orange County, FL parcels and publishes trustworthy, explainable curated datasets: a parcel dimension, distress events, and spatial violation proximity. A heuristic lead score sits on top as one example consumer.

The project should be easy to defend in an interview:
- each component exists for a stated reason
- every guarantee has a test
- an unfamiliar engineer can run it end to end offline with one command

Real estate wholesaling is the domain, not the product.

## 2. Architectural rationale (key decisions)

| Decision | Choice | Why | Rejected alternatives |
|---|---|---|---|
| Storage | PostgreSQL 16 + PostGIS, with schemas `raw`, `staging`, `curated`, `ops` | Data volume is under 1M rows. PostGIS spatial joins are the main technical differentiator. One engine keeps transactions and lineage simple. | A data lake plus Spark (no workload justification); a separate warehouse (no need). |
| Layering | raw (append-only JSONB) → staging (typed, validated, per source) → curated (conformed, survivorship applied) | Replay without re-scraping (DE-008), a clean quarantine point (DE-039), and one place for survivorship rules (DE-003, DE-011). | Direct upserts into entity tables (the current design and the source of most defects). |
| Transform language | Plain SQL files in `sql/`, executed in order by a ~100-line Python runner. Each step is one transaction. | Set-based, testable against real Postgres, and easy to show in an interview. About ten models do not need a framework. | dbt-core: genuinely useful for tests, docs and lineage, but adds a toolchain. Recommended only in the 60 h scenario, and only if the author will learn it properly. pandas transforms: the current approach, row-by-row and untestable at the DB level. |
| Orchestration | Airflow 3.x, **one** DAG, LocalExecutor, custom image built from official constraints. The tasks call a project CLI. | Demonstrates scheduling semantics, data intervals, retries, idempotent reruns and backfills, which are the things a DE interviewer asks about. | Celery + Redis (no parallelism need); 8 DAGs chained by sensors (broken, DE-010); cron only (cannot demonstrate backfill semantics). |
| Execution core | A `wholesale` Python package with a CLI: `wholesale run --as-of YYYY-MM-DD --mode fixtures\|live [--steps ...]` | Airflow becomes a thin scheduler. Every step can be run and tested without Airflow, and the CI end-to-end test uses the same entry point. | Business logic inside DAG files (current, DE-012). |
| Reproducibility | Committed fixture snapshots of the source API responses, synthetic or pseudonymized, at about 1–5k parcels. `--mode fixtures` replays them through the same HTTP client via a transport adapter. | Runs offline, needs no credentials, gives deterministic results, and removes PII (DE-028). | Live scraping in the demo (source drift, outages, licensing ambiguity). |
| Dependency management | `pyproject.toml` + `uv.lock`; Python 3.12 everywhere; Airflow only in its own image | DE-019 | — |
| Serving | Curated SQL views. Optionally a 3–4 endpoint read-only FastAPI, in the 60 h scenario only. | Consumers read contracts (views), not tables. | The current API, dashboard, cache and auth (they add surface area, not data engineering signal). |
| ML | None in the core. Optionally a point-in-time feature table as a downstream consumer (60 h). | No outcome labels exist (DE-031). | Keeping any of the current four ML stacks. |

## 3. Target diagram

```mermaid
flowchart LR
  subgraph Sources
    S1[ArcGIS tax sales]
    S2[ArcGIS foreclosures]
    S3[ArcGIS parcels]
    S4[Socrata code violations]
    FX[(tests/fixtures/snapshots/*<br/>committed, PII-free)]
  end

  subgraph Extract["extract (per source)"]
    X["HTTP client: retry+backoff,<br/>ArcGIS paging (resultOffset),<br/>expected-count reconcile,<br/>typed errors"]
  end

  subgraph PG["PostgreSQL + PostGIS"]
    direction LR
    subgraph raw
      R1[("raw.source_records<br/>run_id, source, source_record_id,<br/>fetched_at, payload jsonb, payload_sha256<br/>UNIQUE(source, source_record_id, payload_sha256)")]
    end
    subgraph staging
      ST1[(stg_tax_deed_applications)]
      ST2[(stg_foreclosure_cases)]
      ST3[(stg_parcels + geom)]
      ST4[(stg_code_violations + geom)]
      Q[(ops.quarantine)]
    end
    subgraph curated
      C1[(dim_parcel<br/>PK parcel_id, geom Point 4326, GiST)]
      C2[(fct_distress_event<br/>tax_deed / foreclosure / violation<br/>first_seen_run, last_seen_run, is_current)]
      C3[(parcel_violation_proximity<br/>as_of_date, n_within_400m, nearest_m)]
      C4[(lead_score_daily<br/>PK parcel_id, as_of_date)]
      V[[views: v_current_leads, v_parcel_profile]]
    end
    subgraph ops
      O1[(pipeline_runs)]
      O2[(pipeline_run_steps<br/>rows_in/out/rejected)]
      O3[(dq_results)]
    end
  end

  S1 & S2 & S3 & S4 -->|live mode| X
  FX -->|fixtures mode| X
  X --> R1
  R1 --> ST1 & ST2 & ST3 & ST4
  ST1 & ST2 & ST3 & ST4 -.rejects.-> Q
  ST1 & ST2 & ST3 & ST4 --> DQ{{DQ gate<br/>blocking}}
  DQ -->|pass| C1 & C2
  C1 & ST4 -->|ST_DWithin + GiST| C3
  C1 & C2 & C3 --> C4 --> V
  DQ -->|fail| O3
  X & DQ & C4 --> O2 --> O1
```

```mermaid
flowchart LR
  subgraph "Airflow DAG: wholesale_daily (schedule @daily, catchup=True, max_active_runs=1)"
    e1[extract.tax_sales] --> l[load_raw]
    e2[extract.foreclosures] --> l
    e3[extract.parcels] --> l
    e4[extract.violations] --> l
    l --> s[stage] --> g[dq_gate] --> p[publish_curated] --> sp[spatial_enrich] --> sc[score] --> rc[reconcile_report]
  end
```

Each task runs `wholesale run --as-of {{ data_interval_end | ds }} --steps <name>`. XCom carries only `run_id`.

## 4. Components: retain, refactor, remove

### Retain, lightly refactored
- `transformers/coordinate_transformer.py`: the EPSG:2881→4326 logic is correct. Keep it for sources that deliver State Plane coordinates, or replace it with `ST_Transform` in SQL.
- `transformers/address_standardizer.py`, used for display-address normalization only, never as an entity key.
- `scrapers/*` request and parse logic, moved into one `extract` module. Add pagination, retries and typed errors. Remove the swallow-and-return-`[]` behaviour.
- Pydantic source models (`models/property.py`, `foreclosure.py`, `property_record.py`), as staging contracts.
- `utils/logger.py` (structlog), with run-ID binding added.
- `config/settings.py` (pydantic-settings), with secret defaults removed.
- Heuristic scoring logic from `scoring/lead_scoring.py`. Reimplement it as SQL or one pure function over curated rows, keep one version only, and label it a heuristic.

### Refactor substantially
- **Schema.** Replace the 1:1 `tax_sales` / `foreclosures` / `property_records` tables with the staging/curated model in §3, under one squashed Alembic baseline.
- **Run tracking.** Replace `data_ingestion_runs` with `ops.pipeline_runs` / `ops.pipeline_run_steps`, written in autonomous transactions. Every data row in raw and staging carries `run_id`.
- **Tests.** Move to PostGIS-backed tests that build the schema with Alembic.

### Remove
| Component | Reason |
|---|---|
| `src/wholesaler/ml/**`, `features/`, `models/anomaly_detector.py`, `models/clusterer.py`, `pipelines/batch_scoring.py`, `scoring/composite_scoring.py`, `models/*.joblib`, `ml_*` DAGs and tables, `scripts/train_models.sh` | No labels; leakage; broken (DE-031, DE-032) |
| `src/wholesaler/api/auth.py`, `cache.py`, `routers/predictions.py`, Redis service | Decorative or broken (DE-027, DE-033) |
| `src/wholesaler/frontend/**`, `Dockerfile.dashboard`, `.streamlit/`, `STREAMLIT_CLOUD_DEPLOYMENT.md`, `requirements-streamlit.txt` | Not data engineering; dilutes the project. Can be revived later as a separate consumer repository. |
| `dags/daily_property_ingestion.py`, `daily_transformation_pipeline.py`, `daily_lead_scoring.py`, `tier_a_alert_notifications.py`, `data_quality_checks.py`, `seed_based_ingestion.py` | Replaced by one DAG |
| `src/data_ingestion/`, `UPDATED_PROFITABILITY_SCORER.py`, `graph/`, `monitoring/data_quality.py`, `enrichment/` vs `enrichers/` duplication, `etl/seed_merger.py`, `pipelines/deduplication.py` address soft-delete | Dead, duplicated or harmful (DE-015, DE-025, DE-035) |
| `scripts/create_database_tables.py` and most `scripts/*` | Destructive or ad hoc (DE-034) |
| `docs/phases`, `docs/summaries`, `docs/profitability`, `.github/copilot-instructions.md`, `.github/GITHUB_ACTIONS_GUIDE.md` | Overstated or generated (DE-036). Replace with README + ADRs. |
| Celery executor, Redis, Airflow webserver basic-auth defaults | Unjustified infrastructure |

## 5. Data layer boundaries and contracts

| Layer | Write pattern | Key | Retention | Contract |
|---|---|---|---|---|
| `raw.source_records` | Append-only `INSERT … ON CONFLICT DO NOTHING` | `(source, source_record_id, payload_sha256)` | Forever (small) | Payload stored exactly as received; `fetched_at` UTC; `run_id` |
| `staging.stg_*` | Per run: delete-insert the `run_id` partition inside one transaction | `(run_id, source_record_id)` | Last N runs | Typed columns, parsed dates (explicit formats, UTC), `geom geometry(Point,4326)` validated with `ST_IsValid` and the county bbox, normalized `parcel_id ~ '^\d{15}$'`. Rejects go to `ops.quarantine` with a rule name. |
| `curated.dim_parcel` | `MERGE`/upsert from staging using documented survivorship: parcels source > foreclosure > tax-sale for attributes; `COALESCE` never overwrites non-null with null | `parcel_id` | Current; optional SCD2 (60 h) | NOT NULL `parcel_id`, `geom`; FK target |
| `curated.fct_distress_event` | Snapshot diff per source: upsert seen events (`last_seen_run = run`), mark unseen events `is_current = false` | `(event_type, source_event_id)` | Forever | FK to `dim_parcel`; `event_date`; `first_seen_run`, `last_seen_run`, `is_current` |
| `curated.parcel_violation_proximity` | Recomputed per `as_of_date` in one statement | `(parcel_id, as_of_date)` | Forever | `ST_DWithin` on geography with a 402.336 m radius; nearest distance via `LATERAL … ORDER BY geom <-> p.geom LIMIT 1` |
| `curated.lead_score_daily` | `INSERT … ON CONFLICT (parcel_id, as_of_date) DO UPDATE` | `(parcel_id, as_of_date)` | Forever | Deterministic given curated inputs for that `as_of_date`; replaces `lead_scores` + `lead_score_history` |
| `ops.*` | Autonomous transactions | `run_id` | Forever | Every step records `rows_in`, `rows_out`, `rows_rejected`, `status`, `error` |

## 6. Pipeline execution semantics

- **Run identity.** `run_id` is a UUID; `as_of_date` is the logical date. The pair `(as_of_date, mode)` is the idempotency key for curated outputs.
- **Idempotency.**
  - Rerunning any step for the same `as_of_date` produces a byte-identical curated state, excluding `ops` timestamps.
  - Raw dedupes on the payload hash.
  - Staging partitions are replaced, not appended.
  - Curated writes are upserts on natural keys, with deterministic survivorship.
- **Atomicity.**
  - Each step is one database transaction.
  - `publish_curated` commits all curated tables together, or none of them.
  - A failure at any point leaves curated at the previous good state.
- **Interruption.**
  - A kill during extract leaves partial raw rows. They are harmless: deduplicated, and not yet staged.
  - A kill during stage or publish rolls back.
  - The retry reruns the step.
  - Proven by a failure-injection test (§8).
- **Incremental vs full.**
  - The sources are current-state snapshots, so each run extracts the full list. ArcGIS volumes are small.
  - Violations are incremental by `casedt >= as_of - lookback`, followed by a periodic full refresh.
  - Change detection uses the payload hash.
- **Backfill.**
  - For fixtures, `catchup=True` with dated snapshot directories demonstrates backfill.
  - Live sources cannot be backfilled historically. That is a documented limitation; history accumulates from raw over time.
- **Concurrency.**
  - `max_active_runs=1`.
  - `pg_advisory_xact_lock(hashtext('publish'))` in publish guards against manual CLI runs overlapping with Airflow.

## 7. Data quality guarantees (each backed by a test)

1. Every raw record is either staged, quarantined with a rule, or identified as an unchanged duplicate. Reconciliation: `raw_in = staged + quarantined + duplicate`, per source per run.
2. No curated attribute changes from non-null to null because of a lower-priority source.
3. Every `fct_distress_event` row references an existing `dim_parcel`. Enforced by an FK.
4. Every curated geometry is valid, SRID 4326, and inside the Orange County bounding box. Enforced by CHECK constraints and staging rules.
5. Each source returns at least 1 row and at least X% of the previous successful run's count; otherwise the run fails before publish.
6. Rerunning the same `as_of_date` is a no-op on curated data (idempotency test).
7. Events absent from the latest snapshot are `is_current = false` within one run.

## 8. Operational requirements

- **Observability**
  - structlog JSON with `run_id`, `step` and `source` bound.
  - `ops.pipeline_run_steps` holds the counts.
  - A `wholesale report --last 7` command prints a run table, reconciliation and freshness.
- **Freshness.** A view `ops.v_source_freshness` lists the last successful extract per source. The DQ gate warns at more than 2 days and fails at more than 7.
- **Alerting.** One Airflow `on_failure_callback` that logs, plus an optional webhook. No email or SMTP plumbing.
- **Recovery runbook** (in the README). Covers: identify the failed step from `ops.pipeline_run_steps`, inspect `ops.quarantine`, fix, rerun `wholesale run --as-of … --steps <failed>..`.
- **Resource bounds.** Streamed extraction, writing raw in pages of 1,000. No full-dataset pandas frames. The demo runs in under 2 GB RAM and under 2 minutes.
- **Failure-injection tests:**
  - kill after 50% of raw pages
  - DB unavailable at publish
  - malformed page
  - schema drift (missing field)
  - empty source
  - duplicate records
  - two concurrent publishes

## 9. Explicit non-goals

- No predictive ML, no outcome labels, no model registry.
- No dashboard, authentication, caching, or multi-tenant API.
- No Kafka, Spark, Kubernetes or cloud services. The volume is about 10⁵ rows per day.
- No claim of commercial accuracy for ARV or profit estimates.
- No historical backfill of live sources from before the first ingest.
- No real-time or streaming ingestion.

## 10. Minimal coherent subset (if the 30 h budget slips)

If time runs short, the core is:

**fixtures → raw → staging (+quarantine) → curated `dim_parcel` + `fct_distress_event` → PostGIS proximity**

It runs from the CLI with Postgres-backed tests and CI. Airflow is the first thing to cut, because the CLI already demonstrates idempotency and recovery. Keep the PostGIS proximity step: it is the differentiator.
