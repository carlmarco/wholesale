# Current Architecture (as implemented)

I derived this from the executable code and the runtime checks in `VERIFICATION.md`, not from `README.md` or `docs/`. Where the code and the documentation disagree, the code is described here and the gap is listed in §6.

## 1. System overview

```mermaid
flowchart LR
  subgraph External["External sources (live HTTP, no snapshots)"]
    TS["Orange County tax sales<br/>ArcGIS FeatureServer (GeoJSON)"]
    FC["Orange County foreclosures<br/>ArcGIS MapServer L44 (JSON)"]
    PA["Property Appraiser parcels<br/>ArcGIS MapServer L216 (JSON)"]
    CV["City of Orlando code violations<br/>Socrata k6e8-nw6w"]
    CSV[("data/code_enforcement_data.csv<br/>manual download, not in repo")]
  end

  subgraph PathA["Path A: 'daily' DAG chain (02:00→03:00→04:00)"]
    A1["daily_property_ingestion<br/>TaxSaleScraper / ForeclosureScraper<br/>→ TaxSaleLoader / ForeclosureLoader"]
    A2["daily_transformation_pipeline<br/>GeoPropertyEnricher (pandas)<br/>+ address dedup soft-delete"]
    A3["daily_lead_scoring<br/>LeadScorer.score_lead → LeadScoreLoader<br/>+ history snapshots"]
    A1 -. "ExternalTaskSensor<br/>(misaligned)" .-> A2 -. "sensor (misaligned)" .-> A3
  end

  subgraph PathB["Path B: seed_based_ingestion (03:00)"]
    B1["collect_seeds<br/>IngestionPipeline"] --> F1[("data/processed/seeds.json<br/>overwritten each run")]
    F1 --> B2["enrich_seeds<br/>UnifiedEnrichmentPipeline<br/>(+ re-download 50k violations,<br/>+ PropertyScraper per parcel)"]
    B2 --> F2[("data/processed/enriched_seeds.parquet<br/>overwritten each run")]
    F2 --> B3["load_to_db<br/>EnrichedSeedLoader<br/>(+ materialize properties)"]
    B3 --> B4["merge_seeds<br/>SeedMerger (fill-nulls)"]
    B4 --> B5["score<br/>LeadScorer.score_seed_based_lead"]
  end

  subgraph DB["PostgreSQL + PostGIS (no spatial queries)"]
    P[(properties)]
    T[(tax_sales)]
    F[(foreclosures)]
    R[(property_records)]
    V[(code_violations<br/>never written)]
    E[(enriched_seeds)]
    L[(lead_scores)]
    H[(lead_score_history)]
    RUN[(data_ingestion_runs)]
    MFS[(ml_feature_store)]
    MR[(model_registry)]
  end

  TS --> A1
  FC --> A1
  TS --> B1
  FC --> B1
  CV --> B1
  CV --> B2
  PA --> B2
  CSV --> A2
  CSV --> B2

  A1 --> P & T & F & RUN
  A2 --> P
  A3 --> L & H & RUN
  B3 --> E & P & T & F & R & RUN
  B4 --> P & E
  B5 --> L

  subgraph Consumers
    DQ["data_quality_checks (06:00)<br/>report-only"]
    ALERT["tier_a_alert_notifications (05:00)"]
    MLF["ml_feature_materialization (05:00)"]
    MLT["ml_model_training (Sun 02:00)"]
    API["FastAPI (unauthenticated)"]
    UI["Streamlit dashboard<br/>(or demo JSON on Streamlit Cloud)"]
  end
  DB --> DQ & ALERT & MLF & API
  MLF --> MFS --> MLT --> MR
  API --> UI
```

Points to note in the diagram:
- Two independent pipelines write the same curated tables, and both run at 03:00 (DE-011).
- Nothing persists between external HTTP calls and the database except two overwritten files (DE-008, DE-009).
- PostGIS is installed, but every spatial computation runs in pandas (DE-013).

## 2. Data lifecycle as implemented

| Stage | Where it lives | Implementation | Guarantees actually provided |
|---|---|---|---|
| Acquisition | `src/wholesaler/scrapers/*.py`, `ingestion/pipeline.py` | `requests` (ArcGIS) and `sodapy` (Socrata). The ArcGIS scrapers make one request each with no pagination. Socrata is paginated at 50k per page. There is no retry adapter. | None. Errors become `[]` (DE-005); results may be truncated (DE-007). |
| Raw persistence | `data/processed/seeds.json` (path B only) | A JSON dump of `SeedRecord`s, overwritten each run | None. Not versioned, not run-scoped (DE-008, DE-009). |
| Normalization | Pydantic models (`models/property.py`, `foreclosure.py`, `property_record.py`); `AddressStandardizer` | Field-level Pydantic validation (lat/long ranges); records that fail are dropped with a log line. `normalize_parcel_id` strips non-digits. | Partial. Rejects are not quarantined (DE-039). |
| Entity resolution | Parcel ID as natural key; address-string dedup in path A | Tax sale, foreclosure and parcel records join by normalized parcel ID. Code violations have no parcel ID and are matched only by radius for tax-sale seeds. | Parcel-key joins are sound. Address dedup is destructive (DE-015). Violations mostly unresolved (DE-016). |
| Geospatial enrichment | `enrichers/geo_enricher.py`, `transformers/coordinate_transformer.py` | pyproj EPSG:2881 (NAD83(HARN) Florida East, ftUS) → 4326 with `always_xy=True`, plus an Orlando bounding-box filter. Haversine over `iterrows()`, 0.25 mi radius. | The CRS choice is correct for Orange County. Distance math is acceptable (R = 3,956 mi). O(P×V) cost; results are discarded in path A (DE-004). |
| Curated entity | `properties`, `tax_sales`, `foreclosures`, `property_records` | Core `INSERT … ON CONFLICT DO UPDATE` keyed on parcel; `SeedMerger` ORM updates | Idempotent row counts (R2), but NULL overwrites (DE-003), non-deterministic survivorship (DE-011), no deletions handling (DE-020). |
| Features / scores | `scoring/lead_scoring.py`, `scoring/scorers.py`, `scoring/profitability_scorer.py` | Python heuristics; ARV is the assessor's market value, or a multiplier of assessed value | Deterministic given its inputs, but the inputs are unstable. |
| History | `lead_score_history` | Daily snapshot keyed on `date.today()` | Breaks on the second write in a day (DE-006). |
| Serving | FastAPI `src/wholesaler/api`; Streamlit `src/wholesaler/frontend` | ORM reads; Redis cache | No auth (DE-027); several endpoints broken (DE-033). |
| ML | `src/wholesaler/ml/**`, `models/*.joblib` | Four parallel stacks | No functional prediction path (DE-031, DE-032). |

## 3. Subsystem inventory

**Status codes:**
1. Implemented and verified
2. Implemented but unverified
3. Partially implemented
4. Stubbed or mocked
5. Documented but not implemented
6. Deprecated or abandoned

"Verified" requires execution evidence from this audit or from passing tests that exercise the real behaviour.

| Subsystem | Location | LOC | Status | Quality / evidence |
|---|---|---:|---|---|
| Configuration | `config/settings.py` | 99 | 1 | pydantic-settings; works. Secrets defaulted in code (DE-029). |
| Logging | `src/wholesaler/utils/logger.py` | 80 | 1 | structlog JSON/console; works. No run correlation. |
| Tax-sale scraper | `src/wholesaler/scrapers/tax_sale_scraper.py` | 191 | 3 | Unit tests pass with mocks. No pagination; swallows errors (R4). |
| Foreclosure scraper | `scrapers/foreclosure_scraper.py` | 254 | 3 | Same as tax-sale; local-timezone timestamp conversion (DE-022). |
| Property appraiser scraper | `scrapers/property_scraper.py` | 388 | 3 | Batching by parcel list with a 0.5 s sleep; swallows errors. |
| Code-violation scraper | `scrapers/code_violation_scraper.py` | 122 | 2 | Paginates correctly; no retry; source returns no parcel key. |
| Seed ingestion | `src/wholesaler/ingestion/` | 182 | 2 | Thin orchestration over the scrapers; output is a file. |
| Coordinate transform | `transformers/coordinate_transformer.py` | 175 | 1 | Tests pass; EPSG:2881 is appropriate. |
| Address standardizer | `transformers/address_standardizer.py` | 293 | 1 | 14 tests pass; regex-based, US-only. |
| Geo enrichment (pandas) | `enrichers/geo_enricher.py` | 332 | 1 (algorithm) / 3 (integration) | Tests pass; O(P×V); output discarded in path A. |
| Unified enrichment | `enrichment/pipeline.py`, `property_enricher.py` | 504 | 2 | 2 tests pass; injects synthetic values (DE-016). |
| ORM models | `src/wholesaler/db/models.py`, `base.py` | 1,192 | 3 | Diverges from the migrations (DE-001). SQLite type shim. |
| Migrations | `alembic/` | 1,152 | 3 | `upgrade` runs; `check` and `downgrade` fail (DE-001, DE-018). |
| Repository layer | `db/repository.py` | 1,103 | 3 | Upserts work on create_all; NULL clobbering, `updated_at`, `bulk_upsert` broken (R2). |
| ETL loaders | `etl/loaders.py` | 959 | 3 | Fail on a migrated DB (R1); transaction misuse (DE-002). |
| Seed merger | `etl/seed_merger.py` | 310 | 2 | Redundant with the loader materialization (DE-025). |
| Dedup | `pipelines/deduplication.py` | 245 | 3 | Merge helpers OK; address soft-delete harmful (DE-015). |
| Heuristic scoring | `scoring/lead_scoring.py`, `scorers.py`, `heuristic_scoring.py`, `composite_scoring.py` | ~850 | 3 | Three scoring APIs; 2 scoring tests fail against current tiers. |
| Profitability | `scoring/profitability_scorer.py` (+ root `UPDATED_PROFITABILITY_SCORER.py`) | 158 (+513) | 2 / 6 | Heuristic; root copy abandoned. |
| Airflow DAGs | `dags/*.py` | 2,904 | 3 | Import under a full venv; semantics broken (DE-006, DE-010, DE-014). Compose runtime unverified (DE-012). |
| Notifications | `dags/utils/notifications.py` | 249 | 2 | 15 tests pass with mocks. |
| ML feature store | `ml/features/feature_store.py` | 412 | 3 | Plain inserts vs. a unique constraint; no consumers. |
| ML training / inference | `ml/training/*`, `ml/inference/*`, `ml/models.py` | ~2,400 | 4 | Circular labels; inference falls back to heuristics (DE-031). |
| "Label-free" ML | `features/*`, `models/anomaly_detector.py`, `clusterer.py`, `pipelines/batch_scoring.py` | ~350 | 4 | Outputs computed, then replaced with placeholders. |
| Graph | `src/wholesaler/graph/` | 60 | 6 | No importers; dependency not declared. |
| API | `src/wholesaler/api/` | 1,933 | 3 | No tests; several endpoints 500 (DE-033); auth decorative (DE-027). |
| Dashboard | `src/wholesaler/frontend/` | 2,473 | 3 | Demo mode partially works; CI only `py_compile`s it. |
| Legacy ingestion | `src/data_ingestion/` | 699 | 6 | Marked deprecated, still tested. |
| Scripts | `scripts/` | 2,437 | 2 / 6 | 24 ad-hoc scripts, several `debug_*`; one destructive (DE-034). |
| Docker / compose | `docker-compose.yml`, `Dockerfile.*` | — | 2 | Not runnable here; Airflow runtime likely broken (DE-012). |
| CI | `.github/workflows/ci.yml` | 271 | 5 | Defined, never executed (0 runs). |

## 4. Database schema (effective, from `create_all`)

```mermaid
erDiagram
  properties ||--o| tax_sales : "parcel_id_normalized (unique FK)"
  properties ||--o| foreclosures : "parcel_id_normalized (unique FK)"
  properties ||--o| property_records : "parcel_id_normalized (unique FK)"
  properties ||--o{ code_violations : "parcel_id_normalized (nullable FK, never written)"
  properties ||--o| lead_scores : "parcel_id_normalized (unique FK)"
  lead_scores ||--o{ lead_score_history : "lead_score_id; unique(lead_score_id, snapshot_date)"
  enriched_seeds }o..o| properties : "no FK; unique(parcel, seed_type)"
  ml_feature_store }o..o| properties : "no FK"
  data_ingestion_runs }o..o{ properties : "no relationship (no lineage)"
  model_registry
  properties {
    varchar parcel_id_normalized PK
    varchar parcel_id_original
    varchar situs_address
    numeric latitude
    numeric longitude
    varchar seed_type "comma-separated list"
    bool is_active
  }
```

Observations:
- **1:1 tables make the domain wrong.** `tax_sales`, `foreclosures` and `property_records` are 1:1 with `properties`. A parcel can have several tax-deed applications or foreclosure cases over time; the schema keeps only the latest and overwrites it in place.
- **`seed_type` is a comma-separated string.** It is not normalized, cannot be enforced, and only ever grows.
- **Coordinates are stored 3–4 times** (`properties`, each source table, `enriched_seeds.enriched_data`) as `Numeric`. No geometry column is used.
- **Money and score columns are well typed** (`Numeric(12,2)`, `Numeric(5,2)`). CHECK constraints exist for coordinate ranges, score range and tier.

## 5. Orchestration graph (scheduled)

```mermaid
gantt
  dateFormat HH:mm
  axisFormat %H:%M
  section Path A
  daily_property_ingestion        :a1, 02:00, 30m
  daily_transformation_pipeline (sensor waits for 03:00 ingestion run → never) :crit, a2, 03:00, 60m
  daily_lead_scoring (sensor → never; snapshot dup → fails) :crit, a3, 04:00, 60m
  section Path B
  seed_based_ingestion            :b1, 03:00, 120m
  section Consumers
  tier_a_alert_notifications (sensor → never) :crit, c1, 05:00, 60m
  ml_feature_materialization (sensor → never) :crit, c2, 05:00, 60m
  data_quality_checks (check_postgis fails)  :crit, c3, 06:00, 30m
```

None of the DAGs uses `data_interval_start`/`data_interval_end`. Every one of them processes "current state" according to the wall clock, so catchup and backfill have no meaning, even though `catchup=False` is set.

### Manual steps required for any end-to-end run
1. Provide `data/code_enforcement_data.csv`. It is not in the repository; geo enrichment fails without it.
2. Create the schema with `create_all` (`scripts/create_database_tables.py`). The documented `alembic upgrade head` produces an unusable schema (DE-001).
3. Get network access to three county/city endpoints. Socrata credentials are optional but rate-limited without a token.
4. For Airflow: build a custom image that does not yet exist (DE-012), then unpause the DAGs (`DAGS_ARE_PAUSED_AT_CREATION=true`).
5. For the API ML endpoints: train models. The committed lead model symlink is dangling.

## 6. Documented vs implemented

| Documented (README / docs) | Implemented |
|---|---|
| "Production-grade" system | Prototype with multiple critical data-corruption paths |
| PostGIS spatial data, "GeoAlchemy2 Geography type automatically creates GIST index on coordinates" (`models.py:132`) | `properties` has no geometry column; no spatial SQL anywhere |
| `data/raw`, `data/processed`, `data/features` layered directories | Only `data/processed/seeds.json` and `enriched_seeds.parquet`, overwritten |
| Single "Unified Enrichment Pipeline" data flow | Two concurrent pipelines with different semantics |
| Airflow orchestration with dependency sensors | Sensors misaligned; compose image lacks project dependencies |
| "Comprehensive unit tests (115+ passing)" + CI/CD | 236 of 264 pass locally on SQLite; CI never ran |
| "FastAPI REST API with authentication" | Auth exists only for `/users/me`; data endpoints are open |
| "ML Feature Store", "Model Registry", "Hybrid Scoring" | No functioning model; registry calls raise TypeError |
| "Tier A/B leads guaranteed profitable" | Profit is computed from the assessor's value and fallback multipliers |
| Alembic migrations as schema source | Migrations were reconstructed after the fact and do not match the models |
| Python 3.13+ | CI, Airflow and conda use 3.11; Docker uses 3.13 |

## 7. Dependency relationships (module level)

```mermaid
flowchart TD
  config --> utils
  scrapers --> models_pyd["models (pydantic)"]
  scrapers --> config
  ingestion --> scrapers
  enrichment --> scrapers
  enrichment --> enrichers --> transformers
  etl --> db
  etl --> models_pyd
  etl --> scoring
  etl --> transformers
  scoring --> ml
  ml --> db
  api --> db
  api --> ml
  api --> scoring
  dags --> etl & scrapers & enrichment & enrichers & scoring & ml & db
  frontend -->|HTTP| api
```

Dependency-direction problems:
- **`scoring` imports `ml`.** `lead_scoring.py` blends model output into heuristic scores, so the "downstream consumer" is wired upstream.
- **`etl` imports `scoring`** (`loaders.py:15`). Loading depends on the scoring domain type.
- **DAGs contain business logic.** Queries, loops and DTO construction sit inline (e.g. `seed_based_ingestion.py:239-317`, `daily_lead_scoring.py:131-222`) instead of calling one tested function per task.
