# Interview Readiness

## 1. Competencies the repository demonstrates

Credit is given only where code exists and works, or nearly works.

| Competency | Evidence | Strength today |
|---|---|---|
| Integrating heterogeneous public APIs (ArcGIS REST, Socrata) | `src/wholesaler/scrapers/*` | Moderate. Requests and parsing work; there is no paging, retries or error semantics. |
| Coordinate reference system handling | `transformers/coordinate_transformer.py`: EPSG:2881 → 4326, `always_xy`, Orlando bbox validation | Genuine and correct |
| Relational modelling with constraints and indexes | `db/models.py`: natural keys, FKs, CHECKs, partial domain modelling | Moderate. Undermined by migration drift and 1:1 modelling. |
| Postgres upserts (`ON CONFLICT`) | `db/repository.py` | Present, but the semantics are flawed (DE-003) |
| Structured logging, typed config | structlog, pydantic-settings | Good basics |
| Airflow DAG authoring | 8 DAGs | Syntax-level only. Semantics broken (DE-006, DE-010). |
| Unit testing with mocks | 236 passing tests | Exercises code paths more than invariants |

Not demonstrated today:
- layered data modelling
- idempotent, recoverable pipelines
- data quality enforcement
- lineage
- spatial SQL
- reproducible environments
- working CI

## 2. Architectural decisions the author must be able to defend

These apply after scenario 2. For each, the author should be able to argue both sides.

1. **Why Postgres + PostGIS, and not a warehouse or lakehouse?** Volume (about 10⁵–10⁶ rows), transactional publish, spatial operators, single-node simplicity. Also: what would change at 100× the volume.
2. **Why raw / staging / curated?** Replay, quarantine, survivorship in one place. And the cost: storage and extra steps.
3. **Why store raw payloads as JSONB with a hash?** Change detection, schema-drift tolerance, and the trade-offs against typed raw tables.
4. **Natural vs surrogate keys.** The parcel ID as natural key: what breaks if the county re-plats or splits a parcel, and how the crosswalk would handle it.
5. **Survivorship rules.** Why the parcels source outranks foreclosure and tax-sale for address and coordinates; why NULL never overwrites.
6. **Snapshot sources and deletions.** How `is_current` / `last_seen_run` are derived, and why SCD2 is (or is not) used for parcels.
7. **Idempotency strategy per layer.** Hash dedupe, partition replace, natural-key upsert. Why not truncate-and-reload.
8. **Transaction boundaries.** Why per-step transactions, why run tracking is autonomous, why the advisory lock exists.
9. **Airflow scope.** Why one DAG, why LocalExecutor, why the tasks call a CLI, what `data_interval_end` means, and why catchup only makes sense in fixtures mode.
10. **Geography vs geometry.** `ST_DWithin` on geography (meters, spherical) versus a projected EPSG:2881 geometry (feet, planar), and the accuracy and performance trade-off, using the benchmark numbers.
11. **Why no ML.** No outcome labels; the previous models had label leakage. What data would be needed: recorded sales or deed transfers after a cutoff date.
12. **Why no dbt** (or why dbt, if adopted).

## 3. Likely interview questions

### Ingestion
- "What happens if the ArcGIS endpoint returns 2,000 records and there are 2,500?" This is exactly DE-007. Explain `exceededTransferLimit` and paging by object ID.
- "The source is down for one of four feeds. What does your pipeline do?"
- "How do you know a run didn't silently drop records?" Answer with the reconciliation equation.
- "A field was renamed upstream. Walk me through what happens."

### Idempotency and recovery
- "If I rerun yesterday's DAG run, what changes in the database?"
- "Your process is killed halfway through publishing. What state is the database in?"
- "Two runs overlap. What prevents corruption?"

### Modelling
- "Why is `tax_sales` not 1:1 with parcels?" Multiple tax-deed applications per parcel over time.
- "How do you represent a foreclosure that disappears from the list?"
- "What's your primary key for a code violation, and what if the city reuses case numbers?"

### Spatial
- "How did you compute 'violations within a quarter mile'? What's the complexity, and which index is used?"
- "What's SRID 2881, and why might distances differ between geography and a projected CRS?"
- "Show me the `EXPLAIN ANALYZE`."

### Testing
- "Why not SQLite for tests?" (The audit found that SQLite-based tests hid six critical defects.)
- "What's an invariant you test that isn't just 'the function returns something'?"

### Orchestration
- "What's the difference between logical date and run time? How does your DAG use it?"
- "What's `depends_on_past`, and when would it hurt?"

### Judgement
- "What did you remove from this project and why?" Strong answer: the ML with leaked labels, address-based dedup, decorative auth.
- "What would you do with another month?"

## 4. Implementation details the author must know cold

- How `INSERT … ON CONFLICT DO UPDATE` treats NULLs, and why `onupdate` does not fire for Core upserts (DE-023).
- Why a failed statement aborts the Postgres transaction, and what `SAVEPOINT` / `begin_nested()` does (DE-002).
- The ArcGIS query parameters actually used (`where`, `outFields`, `outSR`, `resultOffset`, `resultRecordCount`, `returnCountOnly`, `orderByFields`).
- What `normalize_parcel_id` does, and its failure modes. For example, a numeric parcel read by pandas as a float loses its leading zeros.
- The exact survivorship rules and reconciliation equation (they should be written in the README).
- The GiST index definitions, and the `EXPLAIN` output before and after.
- The time zone policy: UTC storage, and how epoch-millisecond ArcGIS dates are converted.
- What each `ops` table records, and how to find the cause of a failed run in under two minutes.

## 5. Objections a senior engineer is likely to raise

These are the objections a reviewer would raise **about the repository as it is now**:
1. "Your 'production-grade' README contradicts code that wipes coordinates daily." (DE-004, DE-036)
2. "Your migrations don't match your models; did you ever run `alembic upgrade` on a clean database?" (DE-001)
3. "Your tests use SQLite for a PostGIS project." (DE-017)
4. "CI has never run." (`VERIFICATION.md` §2.3)
5. "Your ML label is a boolean OR of two of its own features." (DE-031)
6. "You have real people's names from foreclosure records in a public repository." (DE-028)
7. "Eight DAGs chained by sensors that can't line up; why not one DAG?" (DE-010)
8. "PostGIS is installed but never queried." (DE-013)
9. "There is about 12k lines of documentation for about 25k lines of code, much of it generated phase summaries." (DE-036)
10. "Your API has a login endpoint but every data endpoint is public." (DE-027)
11. "The commit history shows the whole system being built in 16 days, 17 commits on one day, with messages like 'this will work now'."

After scenario 2, the likely objections become ordinary design debates:
- "Why not dbt?"
- "Isn't Airflow overkill for one DAG?"
- "How would you scale the spatial join?"

The author should prepare answers to these. They are good interview conversations.

## 6. Exercises: modify and debug the system unaided

Do these without AI assistance and time each one. The author should be able to do all of them before listing the project on a résumé.

1. **Reproduce DE-003 from scratch.** Write a failing test that shows a NULL overwrite, fix it with `COALESCE` in `set_`, and explain the fix aloud.
2. **Break a transaction on purpose.** Insert a record that violates a CHECK constraint mid-batch. Observe `InFailedSqlTransaction`. Implement the fix: either reject before the database, or use a savepoint per row, and justify the choice.
3. **Implement ArcGIS paging** against a fake server fixture that returns 3 pages, including the `exceededTransferLimit` flag and a count reconciliation.
4. **Write the `ST_DWithin` proximity query by hand.** Run `EXPLAIN ANALYZE` with and without the GiST index, and explain the plan difference.
5. **Simulate a delisting.** Remove a foreclosure from fixture day 2, run day 1 then day 2, and verify `is_current` and `last_seen_run`. Then backfill day 1 again and confirm nothing changes.
6. **Kill test.** Start `wholesale run`, kill it with `SIGKILL` during publish, rerun, and prove with table checksums that curated state equals a clean run.
7. **Schema drift.** Rename a field in a fixture payload and trace how the pipeline handles it, end to end: raw preserved, staging quarantine with a rule name, the run marked partial or failed according to the threshold.
8. **Airflow semantics.** Trigger a backfill for 3 logical dates in fixtures mode and explain which `as_of_date` each task used and why.
9. **Migration.** Add a column through Alembic, run upgrade and downgrade round-trips in CI, and explain what `alembic check` compares.
10. **Incident walkthrough.** Given only the `ops` tables, find which source caused yesterday's failure and how many records were affected.

## 7. Résumé bullets

### Supported by today's repository
Each of these is literally true now, but none is strong. I do not recommend listing the project until scenario 1 or 2 is done.
- "Built Python ingestion clients for Orange County ArcGIS REST and City of Orlando Socrata APIs, normalizing four heterogeneous public datasets into a PostgreSQL schema."
- "Implemented Florida State Plane (EPSG:2881) to WGS84 coordinate transformation with pyproj, and geographic proximity enrichment of tax-sale parcels against code-enforcement violations."

Do **not** claim any of the following:
- production-grade
- an ML feature store or model registry
- an authenticated API
- spatial indexing
- 115+ passing tests
- CI/CD

### Bullets to aim for after scenario 2
Use these only once the tests and benchmark actually exist. Replace each `<…>` with the measured value.
- "Designed a layered (raw → staging → curated) PostgreSQL/PostGIS pipeline for four public real-estate data sources. Idempotent reruns are verified by table-checksum tests, and per-run reconciliation (`raw = staged + quarantined + duplicate`) is enforced before publish."
- "Replaced an O(n·m) pandas proximity loop with an indexed PostGIS `ST_DWithin` join, reducing enrichment time from <X> s to <Y> s on <N> parcels × <M> violations (benchmark and `EXPLAIN ANALYZE` in the repository)."
- "Implemented snapshot-diff change tracking (`first_seen` / `last_seen` / `is_current`) so delisted foreclosures and tax sales are retired automatically, instead of persisting as stale leads."
- "Built a fault-tolerant ArcGIS/Socrata extraction layer with pagination, exponential-backoff retries, typed failure modes and source-count reconciliation. Failure-injection tests cover interrupted runs, empty sources and schema drift."
- "Orchestrated the pipeline as a single Airflow DAG driven by data intervals (catchup and backfill in offline fixture mode), with a reproducible one-command Docker demo that needs no credentials."
- "Diagnosed and fixed six critical data-integrity defects in an existing pipeline, including NULL-overwriting upserts, transaction poisoning, and an orchestration task that erased coordinates daily. Each fix is guarded by a Postgres-backed regression test."

The last bullet is also a good interview story: an honest account of finding and fixing your own system's failures is more persuasive than a claim of perfection.
