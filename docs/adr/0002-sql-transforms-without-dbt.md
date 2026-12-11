# ADR 0002: Plain SQL files executed by a small runner, not dbt

**Status:** accepted

## Context
There are about eight models (4 staging, publish, proximity, score). They need to run inside caller-controlled transactions, which keeps publish atomic and lets staging run all-or-nothing.

## Decision
- SQL lives in `src/wholesaler/sql/`, one statement per `;` line ending. `pipeline/sqlfiles.py` (about 40 lines) runs a file on a connection the caller owns.
- Database functions (casts, the parcel-ID normaliser, survivorship rank) live in the Alembic migration, so they are versioned with the schema.
- Tests run the same SQL against PostGIS.

## Consequences
- No second toolchain to learn and defend. Each transaction boundary is explicit in Python (`steps.py`).
- We give up dbt's lineage docs and its declarative tests; the pytest suite covers the same guarantees.
- dbt-postgres becomes worth adopting if the model count grows, or a team needs the docs site. The SQL ports almost unchanged.
