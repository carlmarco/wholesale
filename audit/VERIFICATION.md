# Verification Record

Everything here was executed during the audit on 2026-12-10. No application code was modified. All database work ran against a disposable local PostgreSQL instance created for the audit; no production or shared infrastructure was touched.

## 1. Environment

| Item | Value |
|---|---|
| Host | Linux 6.18 container, 4 vCPU, 15 GiB RAM |
| Repository state | branch `claude/exciting-wright-4pzlou`, HEAD `7afb03b`, clean working tree |
| Python | 3.11 virtualenv (the version used by CI, `environment.yml` and the Airflow image); the system Python is 3.13 |
| Dependency install | `pip install -r requirements.txt` succeeded. The requirements are unpinned, so they resolved to **apache-airflow 3.4.0, SQLAlchemy 2.1.10, pandas 3.1.2, numpy 2.4.6, GeoAlchemy2 0.21.0, scikit-learn 1.9.1, xgboost 3.2.0, fastapi 0.166.0, streamlit 1.68.0**. `docker-compose.yml` uses Airflow **2.10.4** instead (see DE-012, DE-019). |
| Database | PostgreSQL 16.16 + PostGIS 3.4.2 on `127.0.0.1:55432`, data dir `/var/tmp/wholesale_audit_pg`. I first had to upgrade the server from 16.15 to 16.16, because the PostGIS package was built against 16.16 (`undefined symbol: heap_datum_check`). This was a problem with the audit container, not with the repository. |
| Databases | `wholesaler`: schema built by `alembic upgrade head`. `wholesaler_ca`: schema built by `Base.metadata.create_all()`, which is what `scripts/create_database_tables.py` does but without that script's `DROP SCHEMA` step. |
| Docker | No Docker daemon was available, so `docker-compose.yml`, the Dockerfiles and the Airflow containers could not be run. |
| Network | The sandbox network policy blocked outbound access to `services1.arcgis.com`, `ocgis4.ocfl.net` and `data.cityoforlando.net` (HTTP 403 from the proxy). Live collection from those sources was out of scope in any case. |

## 2. Commands and results

### 2.1 Migrations

```bash
DATABASE_URL=postgresql+psycopg2://wholesaler_user:wholesaler_pass@127.0.0.1:55432/wholesaler alembic upgrade head
```
Result: **exit 0**. All four revisions applied: `000000000000 → 5945bc7854d8 → 6f01226d28f2 → cd4eec9402a8`.

```bash
alembic check
```
Result: **FAILED (exit 255)**. Alembic reported pending operations, among them:
- `add_column data_source_timestamp` on `code_violations`, `foreclosures`, `tax_sales` and `property_records`
- `remove_column source_system / source_id / ingested_at` on the same four tables
- index and comment differences

**The migrated schema does not match the ORM models** (DE-001).

```bash
alembic downgrade -1
```
Result: **FAILED**. `NameError: name 'geoalchemy2' is not defined`, raised from `alembic/versions/cd4eec9402a8_.py:202`. The database stayed at `cd4eec9402a8` (DE-018).

### 2.2 Test suite

```bash
DATABASE_URL=...:55432/wholesaler python -m pytest tests/ -p no:cacheprovider -q -o addopts="" -rfE --tb=line
```
Result: **264 collected, 236 passed, 28 failed, 0 skipped, 8.5 s.** Full log: scratchpad `pytest_full.log` (not committed).

| Failure group | Count | Root cause |
|---|---:|---|
| `tests/wholesaler/db/test_models.py`, `test_repository.py`, `test_utils.py` | 9 | Tests were not updated after the model changed (e.g. `NOT NULL constraint failed: lead_scores.distress_score`). SQLite cannot bind `list`/`dict` values to JSONB columns. Decimal-vs-float assertions fail. |
| `tests/wholesaler/etl/test_loaders.py` | 9 | `SQLite Date type only accepts Python date objects` (the tax sale `sale_date` arrives as a string). `AttributeError: coordinates` (DE-024). `parcel_id_original` NOT NULL. Assertions that expect the original parcel format. |
| Scoring tests (`test_scoring.py`, `test_deduplication_and_scoring.py`) | 2 | Expected tiers do not match the current scorer (`'C' == 'A'`, `'A' == 'B'`). |
| `test_priority_leads.py` | 1 | `assert 0 == 1`. |
| Live-network "integration" tests (`*ScraperIntegration::test_fetch_real_*`) | 4 | The tests call real ArcGIS endpoints. The network is blocked here, and the scrapers then return `[]` instead of raising (DE-005). |
| Legacy `tests/data_ingestion/test_tax_sale_scraper.py` | 1 | Same live-network dependency. |
| Other | 2 | Same groups as above (see log). |

Relevant facts about the suite:
- None of the 264 tests touches PostgreSQL or PostGIS. Every DB test creates `sqlite:///:memory:` (for example `tests/wholesaler/db/test_repository.py:24` and `tests/wholesaler/etl/test_loaders.py:24`), and `src/wholesaler/db/base.py:118-129` rewrites Geography and JSONB columns to strings for SQLite. The PostgreSQL `INSERT … ON CONFLICT` upserts run on SQLite only because SQLite also accepts `ON CONFLICT`. Column-type, constraint and PostGIS behaviour is therefore untested.
- The DAG tests (`tests/dags/test_dags.py`) check that modules import and that certain attributes exist. They do not run any task.
- There are no API tests.

### 2.3 CI history

```bash
gh api "repos/carlmarco/wholesale/actions/runs?per_page=15"
```
Result: `{"total_count":0,"workflow_runs":[]}`. **The workflow in `.github/workflows/ci.yml` has never run.** The README's "115+ passing tests" claim is not backed by any CI evidence. The repository is **public**.

### 2.4 DAG import check

```bash
for d in <8 DAG modules>; do python -c "import dags.$d"; done   # from repo root, Airflow 3.4 venv
```
Result: all 8 modules import, and each defines a `dag`. This works only because the venv has every project dependency installed and the repository root is on `sys.path`. The compose Airflow containers have neither (DE-012), so this result says nothing about them.

## 3. Reproducible defects

The scripts are in `audit/repro/`. Run them from the repository root with `DATABASE_URL` pointing at a disposable database.

### R1: loading data into a migrated schema (`audit/repro/r1_loader_on_migrated_db.py`, DB `wholesaler`)
Observed:
- `health_check()` returned **False** against a healthy database (DE-021).
- `TaxSaleLoader.bulk_load` on 3 records:
  - record 1 failed with `UndefinedColumn: column "data_source_timestamp" of relation "tax_sales" does not exist`
  - records 2–3 failed with `InFailedSqlTransaction`
  - `complete_run` then raised `InFailedSqlTransaction`
- The context manager rolled back the whole transaction, **including the `data_ingestion_runs` row**. No trace of the failed run remains in the database (DE-001, DE-002).

### R2: idempotency and overwrite semantics (`audit/repro/r2_idempotency.py`, DB `wholesaler_ca`)
| Check | Observed |
|---|---|
| Run `TaxSaleLoader.bulk_load` twice on the same 5 records | Row counts stable (properties=5, tax_sales=5). Each run reports `inserted: 5`. |
| Does `updated_at` advance on rerun? | **No.** `bool_or(updated_at > created_at)` is false (DE-023). |
| Load a foreclosure with null coordinates for an existing parcel | Property coordinates went from `(28.5463425, -81.5261747)` to **`(None, None)`** (DE-003). |
| Run `LeadScoreLoader.bulk_load` twice on the same day | Second run: `UniqueViolation uq_lead_score_snapshot`, then `PendingRollbackError`. The whole batch and its run-tracking row were rolled back (DE-006, DE-002). |
| `PropertyLoader.bulk_load` | `AttributeError: coordinates` (DE-024). |

### R3: the daily transformation DAG wipes coordinates (`audit/repro/r3_transform_coord_wipe.py`)
The script reproduces `dags/daily_transformation_pipeline.py:79-118` line for line, with a one-row synthetic violations CSV:
- before: 4 of 5 properties had coordinates
- after: **0 of 5**

Proximity metrics were computed and then thrown away (DE-004).

### R4: scrapers when the source is unreachable (`audit/repro/r4_scraper_network_failure.py`)
`TaxSaleScraper.fetch_properties()` and `ForeclosureScraper.fetch_foreclosures()` both logged `api_request_failed` and **returned an empty list without raising** (DE-005).

## 4. Static findings confirmed by direct code inspection (not executed)

- **`daily_lead_scoring` fails on every run that has scores.** `score_leads` loads with `create_history=True` (`dags/daily_lead_scoring.py:117`). `create_snapshots` then inserts a second snapshot for the same `(lead_score_id, date.today())` (`:225-262`), which violates `uq_lead_score_snapshot`. R2 shows the same constraint failing.
- **`data_quality_checks.check_postgis` queries a column that does not exist**, `properties.location` (`dags/data_quality_checks.py:225-230`).
- **`/api/v1/analysis/{id}` reads `tax_sale.opening_bid`** (`src/wholesaler/api/routers/analysis.py:139`). `TaxSale` has no such attribute (`src/wholesaler/db/models.py:139-189`).
- **The API's JWT secret is a hardcoded literal** (`src/wholesaler/api/auth.py:14`), and no data router uses `Depends(get_current_*)`.
- **`models/lead_model.joblib` is a dangling symlink**, and the matching `training_metrics_20251108_170930.json` records `"status": "success"` for it.
- **The distress classifier's label is built from two of its own input features** (`src/wholesaler/ml/training/train_distress_classifier.py:70-72`, `:90-99`).

## 5. Verification blockers

| Blocker | Impact |
|---|---|
| No Docker daemon | Could not verify `docker compose up`, Airflow scheduling, the API/dashboard containers, or the init SQL. DE-012 is therefore classified as suspected (high confidence). |
| External sources blocked | Could not verify ArcGIS pagination limits (DE-007), field schemas, the actual source data volumes, or source availability. |
| No sample `data/code_enforcement_data.csv` in the repository | Geo enrichment cannot run without a manual download. I used a one-row synthetic CSV for R3. |
| Airflow version mismatch | The unpinned install resolves Airflow 3.4. Compose uses 2.10.4. Neither combination is tested by the repository. |

## 6. Claims checked against evidence

| Claim (source) | Status |
|---|---|
| "Production-grade" (`README.md:3`) | **Contradicted.** The critical defects in R1–R4 show otherwise. |
| "Comprehensive unit tests (115+ passing)" (`README.md:44`) | **Partly true.** 236 of 264 pass locally; CI has never run; no test touches PostgreSQL. |
| "PostgreSQL database with … PostGIS" / spatial indexing | **Misleading.** PostGIS is installed, but no query uses a spatial function (DE-013). |
| "Airflow orchestration for daily ETL pipelines" | **Unverified, and likely broken in compose** (DE-010, DE-012). |
| "99.3% successful coordinate transformation rate" (`README.md`) | **Unverified.** No dataset or test in the repository supports it. |
| "Tier A/B leads guaranteed profitable by conservative math" (`README.md:197`) | **Unsupported.** "ARV" is the assessor's market value, or assessed value × 1.1 or 1.25; acquisition cost defaults to 50% of that ARV. |
| "ML Feature Store / Model Registry / Hybrid Scoring" | **Not functional.** No working model reaches inference; the labels are circular or leak (DE-031, DE-032). |
| "FastAPI REST API with authentication" | **Contradicted.** Data endpoints are unauthenticated (DE-027). |
