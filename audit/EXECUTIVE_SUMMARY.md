# Executive Summary: Wholesale Repository Engineering Audit

- **Audit date:** 2026-12-10
- **Commit:** `7afb03b`
- **Method:** static review of all subsystems, plus execution of:
  - the migrations against PostgreSQL 16 / PostGIS 3.4
  - the full test suite
  - four defect reproductions (`audit/repro/`)

No application code was modified. Supporting documents:
- `CURRENT_ARCHITECTURE.md`
- `FINDINGS.md` (42 findings)
- `VERIFICATION.md`
- `TARGET_ARCHITECTURE.md`
- `REMEDIATION_PLAN.md`
- `INTERVIEW_READINESS.md`

## Overall assessment

The repository is an **experimental prototype presented as a production system**. It has real raw material:
- working clients for four public county and city APIs
- a correct State Plane → WGS84 transformation
- a sensible parcel-keyed relational model
- the beginnings of a staging table and run tracking

These pieces do not form a correct pipeline:
- **The documented schema path does not work.** A database built with the documented `alembic upgrade head` cannot be written to by the loaders.
- **The scheduled transformation DAG wipes data.** It nulls every property's coordinates.
- **Upserts lose data.** They overwrite good values with NULL.
- **Source outages look like success.** They are reported as successful empty loads.
- **The lead-scoring DAG cannot succeed.** It writes history snapshots twice per day.
- **Orchestration does not run as described.** The Airflow sensors cannot line up with their upstream schedules, and the compose Airflow image almost certainly cannot import the project.

None of this is caught, because:
- every database test runs on SQLite
- 28 of 264 tests fail
- the CI workflow has never executed

About a third of the code is ML, API, dashboard and documentation surface area that is either broken or circular. It dilutes the data engineering story and invites the most damaging reviewer objections. For example, the distress classifier's label is the boolean OR of two of its own input features.

## Weighted engineering score

| Category | Weight | Score | Justification (key refs) |
|---|---:|---:|---|
| Data correctness and integrity | 20% | **2** | NULL-clobbering upserts (DE-003), coordinate wipe (DE-004), silent empty ingestion (DE-005), likely truncation (DE-007), stale records never retired (DE-020), synthetic values written into source-named columns (DE-016). All of DE-003, DE-004 and DE-005 are reproduced. |
| Pipeline architecture | 15% | **3** | Two competing pipelines writing the same tables (DE-011), no raw layer or replay (DE-008), fixed-path intermediates (DE-009), PostGIS unused (DE-013). Parcel-keyed modelling and the source-specific Pydantic contracts are reasonable foundations. |
| Reliability and recovery | 15% | **2** | Per-row catches inside one transaction poison batches and erase run records (DE-002, reproduced). No retries or backoff in the HTTP clients. Scoring is non-rerunnable (DE-006). No checkpointing. |
| Database engineering | 10% | **3** | Good intent: FKs, CHECKs, indexes, Numeric money. But migrations ≠ models (DE-001), downgrade broken (DE-018), `updated_at` not maintained (DE-023), 1:1 modelling of 1:N events, no spatial columns or queries. |
| Testing and verification | 10% | **3** | 236 tests pass; the transformer, address and scraper-parsing tests are useful. All DB tests use SQLite and missed every critical defect. 28 failing. Live-network tests in the default suite. No API or DAG-execution tests (DE-017). |
| Orchestration | 10% | **2** | Misaligned sensors (DE-010), `depends_on_past` deadlocks, no data-interval usage, deterministic task failure (DE-006), a DQ DAG that cannot fail and queries a missing column (DE-014), likely import failure in compose (DE-012). |
| Code quality and maintainability | 10% | **3** | Readable modules, type hints, structlog, pydantic-settings. But four parallel ML stacks, a deprecated package still tested, a duplicate scorer at the repo root, business logic inside DAGs, SQLite branches in production code (DE-035). |
| Deployment and reproducibility | 5% | **2** | Unpinned dependencies resolve to Airflow 3.4 while compose uses 2.10 (DE-019). Python 3.11 vs 3.13. A required CSV is not in the repo. No offline dataset. Compose unverified. |
| Security | 5% | **3** | As a local demo: hardcoded JWT secret, decorative auth, `trust` DB auth on a published port, committed Fernet key, pickle loading. Real deployment concern: **names of people in foreclosure committed to a public repo** (DE-028). |
| **Weighted total** | 100% | **2.5 / 10** | "Experimental or substantially incomplete" |

Scores are not inflated. Orchestration and Deployment rest partly on high-confidence static analysis, because Docker was unavailable (see `VERIFICATION.md` §5).

## Current project viability

**Not viable as a portfolio piece in its current state.** A reviewer who runs it or reads `loaders.py`, `repository.py` and one DAG will find disqualifying defects within minutes. The README's claims make this worse:
- "production-grade"
- "115+ passing tests"
- "guaranteed profitable"
- "PostGIS"
- "ML feature store"

Each turns an ordinary prototype gap into a credibility problem.

The project is **viable to rehabilitate**. The domain is genuinely interesting: four heterogeneous public sources, a CRS conversion, spatial joins, and snapshot sources with delistings. The core data path is small enough to rebuild correctly in about 30 hours.

## Principal strengths
- **Real, heterogeneous public sources:**
  - ArcGIS FeatureServer GeoJSON
  - ArcGIS MapServer JSON with epoch-millisecond dates
  - Socrata with State Plane coordinates

  These are better material than the usual tutorial datasets.
- **Correct CRS handling.** EPSG:2881 → 4326 with `always_xy` and bounds validation.
- **A natural-key model around normalized parcel IDs**, with reasonable constraints and money types.
- **The seed/staging idea** (`enriched_seeds`, `data_ingestion_runs`) shows awareness of staging and run metadata, even though it is incorrectly implemented.
- **Decent hygiene in places:** structlog, pydantic-settings, Pydantic source models.

## Principal weaknesses
1. Data-corrupting write semantics and transaction misuse (DE-002, DE-003, DE-004).
2. Errors converted into success, so failures are invisible (DE-005, DE-014, DE-016).
3. No raw layer, lineage or reconciliation, so nothing can be audited or replayed (DE-008, DE-026, DE-039).
4. Tests that cannot detect defects, and CI that never ran (DE-017).
5. Schema management broken (DE-001, DE-018).
6. Spread across too many technologies, most non-functional: ML, API auth, Redis cache, Celery, dashboard, eight DAGs (DE-011, DE-031–DE-035).
7. Documentation that contradicts the code (DE-036).

## Critical blockers (must fix before anyone else sees the repository)
1. **DE-028:** remove the PII fixtures, and decide whether to purge them from git history. The repository is public.
2. **DE-001 / DE-018:** make migrations the single working schema source.
3. **DE-003 / DE-004:** stop data destruction (NULL overwrites, coordinate wipe).
4. **DE-005 / DE-002:** make failures fail, and make run records survive failures.
5. **DE-006:** make scoring rerunnable.
6. **DE-031 / DE-036:** remove the leaked-label ML and the unsupported README claims.

## Hiring-manager assessment

**As it stands:** a hiring manager for DE I/II would likely read this as a fast, largely generated prototype: 16 days of history, 12k lines of phase and summary documentation, many technologies, and few working guarantees. It does show initiative and API-integration exposure. It does not show the things DE interviews probe: idempotency, recovery, data quality, modelling of temporal or snapshot data, and testing against the real database. Several findings (DE-004, DE-028, DE-031) are the kind that end a review early.

**After scenario 2 (30 h):** the same domain becomes a compact, defensible project that matches what DE I/II interviews probe:
- layered modelling
- deterministic reruns
- blocking DQ gates with reconciliation
- snapshot-diff change tracking
- a measured PostGIS optimisation
- one correctly parameterised Airflow DAG
- a one-command offline demo

That combination would justify a DE I interview and is credible for DE II screening, provided the author can do the exercises in `INTERVIEW_READINESS.md` §6 unaided.

## Recommendation: **Simplify, then rehabilitate the core**

Do not abandon the project. The sources and the spatial angle are worth more than starting a new tutorial project. Do not try to repair everything either.

1. **Cut** ML, the dashboard, the API auth/cache, Redis/Celery, path-A DAGs, legacy code and the phase docs. That is about 40% of the codebase.
2. **Rebuild** the data path as fixtures → raw → staging (+ quarantine) → DQ gate → curated → PostGIS proximity → heuristic score. Run it from a CLI, with one thin Airflow DAG and Postgres-backed tests.
3. **Prove** each guarantee with a test and each performance claim with a committed benchmark.

## Recommended rehabilitation scope

**Scenario 2: professional portfolio rehabilitation, 30 h** (`REMEDIATION_PLAN.md`):

| Hours | Block | Outcome |
|---|---|---|
| 10 | Scenario 1 | Critical defects fixed, real-DB tests, green CI, honest README, PII removed |
| 3 | Fixture mode + CLI | Offline, deterministic, credential-free demo |
| 2.5 | Raw layer + ops run tracking | Replay, lineage, reconciliation base |
| 4 | Staging + quarantine | Typed contracts, rejected-record traceability |
| 1.5 | Blocking DQ gate | Bad data cannot reach curated |
| 4 | Curated publish | Survivorship, snapshot-diff `is_current`, `lead_score_daily` |
| 3.5 | PostGIS enrichment + benchmark | The project's differentiator, measured |
| 1.5 | Single Airflow 3 DAG | Data-interval semantics, backfill in fixture mode |

If the budget slips, drop Airflow first (`TARGET_ARCHITECTURE.md` §10). Never drop the Postgres-backed tests or the PostGIS step.

## Decisions needed from the author before remediation starts
1. **PII in git history.** Purging requires rewriting history (`git filter-repo`) and force-pushing `main`. Should history be rewritten, or should the fixtures only be removed going forward?
2. **Dashboard/API.** Remove both (recommended), or keep a minimal read-only API (scenario 3.5)? Integration-engineer roles weigh the API more heavily.
3. **Airflow.** Keep a single Airflow 3 DAG (recommended), or demote orchestration to the CLI plus cron to save about 1.5 h?
4. **Data snapshots.** May the author record and commit pseudonymized fixture snapshots of the county API responses? Check the sources' terms of use. Or should the fixtures be fully synthetic?
