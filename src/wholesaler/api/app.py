"""Read-only HTTP API over curated views. Local demo: no auth, no writes.

    uvicorn wholesaler.api.app:app

Endpoints
    GET /parcels/{parcel_id}               parcel profile, current events, latest score
    GET /leads?as_of=&tier=&limit=&offset= ranked leads for a date (default: latest)
    GET /runs?limit=&offset=               pipeline runs, newest first
    GET /runs/{run_id}/reconciliation      per-source counts and DQ results for a run
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import date
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Path, Query
from pydantic import BaseModel
from sqlalchemy import Connection, text

from wholesaler.db import get_engine


def get_conn() -> Iterator[Connection]:
    with get_engine().connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        yield conn


Conn = Annotated[Connection, Depends(get_conn)]

app = FastAPI(title="wholesaler", version="0.2.0", description=__doc__)


class DistressEvent(BaseModel):
    source: str
    event_type: str
    status: str | None
    event_date: date | None
    scheduled_date: date | None
    first_seen_as_of: date
    last_seen_as_of: date


class Score(BaseModel):
    as_of_date: date
    score: int
    tier: Literal["A", "B", "C", "D"]
    components: dict[str, int]


class Parcel(BaseModel):
    parcel_id: str
    situs_address: str | None
    situs_city: str | None
    situs_zip: str | None
    total_mkt: float | None
    year_built: int | None
    latitude: float | None
    longitude: float | None
    geom_source: str | None
    current_events: list[DistressEvent]
    latest_score: Score | None


class Lead(BaseModel):
    parcel_id: str
    score: int
    tier: Literal["A", "B", "C", "D"]
    components: dict[str, int]
    situs_address: str | None
    situs_city: str | None
    total_mkt: float | None


class Page[T](BaseModel):
    items: list[T]
    limit: int
    offset: int
    total: int


class LeadPage(Page[Lead]):
    as_of_date: date | None


class Run(BaseModel):
    run_id: uuid.UUID
    as_of_date: date
    mode: str
    status: str
    started_at: str
    finished_at: str | None
    error: str | None


class SourceReconciliation(BaseModel):
    source: str
    fetched: int
    duplicates: int
    staged: int
    quarantined: int
    balanced: bool


class DQResult(BaseModel):
    check_name: str
    source: str
    status: Literal["pass", "warn", "fail"]
    observed: float | None
    threshold: float | None
    detail: str | None


class Reconciliation(BaseModel):
    run_id: uuid.UUID
    sources: list[SourceReconciliation]
    dq_results: list[DQResult]


ParcelId = Annotated[str, Path(pattern=r"^[0-9]{15}$", description="15-digit GIS parcel ID")]


@app.get("/parcels/{parcel_id}", response_model=Parcel)
def get_parcel(parcel_id: ParcelId, conn: Conn) -> Parcel:
    row = (
        conn.execute(
            text(
                """
            SELECT parcel_id, situs_address, situs_city, situs_zip, total_mkt::float8 AS total_mkt, year_built,
                   ST_Y(geom) AS latitude, ST_X(geom) AS longitude, geom_source
            FROM curated.dim_parcel WHERE parcel_id = :p
            """
            ),
            {"p": parcel_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="parcel not found")
    events = (
        conn.execute(
            text(
                """
            SELECT source, event_type, status, event_date, scheduled_date, first_seen_as_of, last_seen_as_of
            FROM curated.fct_distress_event WHERE parcel_id = :p AND is_current
            ORDER BY source, coalesce(event_date, scheduled_date) DESC NULLS LAST, source_event_id
            """
            ),
            {"p": parcel_id},
        )
        .mappings()
        .all()
    )
    score = (
        conn.execute(
            text(
                "SELECT as_of_date, score, tier, components FROM curated.lead_score_daily "
                "WHERE parcel_id = :p ORDER BY as_of_date DESC LIMIT 1"
            ),
            {"p": parcel_id},
        )
        .mappings()
        .one_or_none()
    )
    return Parcel(
        **row,
        current_events=[DistressEvent(**e) for e in events],
        latest_score=Score(**score) if score else None,
    )


@app.get("/leads", response_model=LeadPage)
def list_leads(
    conn: Conn,
    as_of: Annotated[date | None, Query(description="default: latest scored date")] = None,
    tier: Annotated[Literal["A", "B", "C", "D"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> LeadPage:
    if as_of is None:
        as_of = conn.execute(
            text("SELECT max(as_of_date) FROM curated.lead_score_daily")
        ).scalar_one()
    params = {"as_of": as_of, "tier": tier, "limit": limit, "offset": offset}
    where = "l.as_of_date = :as_of AND (CAST(:tier AS text) IS NULL OR l.tier = :tier)"
    total = conn.execute(
        text(f"SELECT count(*) FROM curated.lead_score_daily l WHERE {where}"), params
    ).scalar_one()
    rows = (
        conn.execute(
            text(
                f"""
            SELECT l.parcel_id, l.score, l.tier, l.components, p.situs_address, p.situs_city,
                   p.total_mkt::float8 AS total_mkt
            FROM curated.lead_score_daily l JOIN curated.dim_parcel p USING (parcel_id)
            WHERE {where}
            ORDER BY l.score DESC, l.parcel_id
            LIMIT :limit OFFSET :offset
            """
            ),
            params,
        )
        .mappings()
        .all()
    )
    return LeadPage(
        items=[Lead(**r) for r in rows], limit=limit, offset=offset, total=total, as_of_date=as_of
    )


@app.get("/runs", response_model=Page[Run])
def list_runs(
    conn: Conn,
    limit: Annotated[int, Query(ge=1, le=200)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[Run]:
    total = conn.execute(text("SELECT count(*) FROM ops.pipeline_runs")).scalar_one()
    rows = (
        conn.execute(
            text(
                """
            SELECT run_id, as_of_date, mode, status, started_at::text AS started_at,
                   finished_at::text AS finished_at, error
            FROM ops.pipeline_runs ORDER BY started_at DESC, run_id LIMIT :limit OFFSET :offset
            """
            ),
            {"limit": limit, "offset": offset},
        )
        .mappings()
        .all()
    )
    return Page[Run](items=[Run(**r) for r in rows], limit=limit, offset=offset, total=total)


@app.get("/runs/{run_id}/reconciliation", response_model=Reconciliation)
def run_reconciliation(run_id: uuid.UUID, conn: Conn) -> Reconciliation:
    exists = conn.execute(
        text("SELECT 1 FROM ops.pipeline_runs WHERE run_id = :r"), {"r": run_id}
    ).scalar_one_or_none()
    if exists is None:
        raise HTTPException(status_code=404, detail="run not found")
    sources = (
        conn.execute(
            text(
                "SELECT source, fetched, duplicates, staged, quarantined, balanced "
                "FROM ops.v_reconciliation WHERE run_id = :r ORDER BY source"
            ),
            {"r": run_id},
        )
        .mappings()
        .all()
    )
    dq = (
        conn.execute(
            text(
                "SELECT check_name, source, status, observed::float8 AS observed, threshold::float8 AS threshold, detail "
                "FROM ops.dq_results WHERE run_id = :r ORDER BY check_name, source"
            ),
            {"r": run_id},
        )
        .mappings()
        .all()
    )
    return Reconciliation(
        run_id=run_id,
        sources=[SourceReconciliation(**s) for s in sources],
        dq_results=[DQResult(**d) for d in dq],
    )
