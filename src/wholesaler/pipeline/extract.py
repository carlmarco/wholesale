"""Extract one source into the raw layer.

* Each page is written in its own transaction (bounded memory, bounded loss on a kill).
* ``raw.source_records`` is append-only and content-addressed: an unchanged payload is not
  stored twice (``ON CONFLICT DO NOTHING`` on ``(source, source_record_id, payload_sha256)``).
* ``raw.extract_manifest`` records which payloads this run observed. A retried extract
  first clears this run's manifest for the source, so a partial earlier attempt is replaced.
* ``ops.source_extracts`` is written only after the last page, so downstream steps can tell
  a complete extract from an interrupted one.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine, text

from wholesaler.config import Settings
from wholesaler.extract.http import HttpClient
from wholesaler.extract.sources import (
    CODE_VIOLATIONS,
    DISTRESS_SOURCES,
    PARCELS,
    SOURCES,
    Payload,
    arcgis_pages,
    parcel_where_clauses,
    socrata_pages,
    socrata_where,
)
from wholesaler.pipeline.runs import Run, StepResult

VIOLATION_LOOKBACK_DAYS = 365


class ExtractPrerequisiteError(RuntimeError):
    pass


def canonical_json(payload: Payload) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def payload_sha256(payload: Payload) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


_INSERT_RAW = text(
    """
    INSERT INTO raw.source_records
        (source, source_record_id, payload, payload_sha256, first_run_id, first_fetched_at)
    SELECT :source, x.source_record_id, x.payload, x.payload_sha256, :run_id, :fetched_at
    FROM jsonb_to_recordset(CAST(:rows AS jsonb))
         AS x(source_record_id text, payload jsonb, payload_sha256 text)
    ON CONFLICT (source, source_record_id, payload_sha256) DO NOTHING
    """
)

_INSERT_MANIFEST = text(
    """
    INSERT INTO raw.extract_manifest (run_id, source, source_record_id, raw_record_id, fetched_at)
    SELECT :run_id, :source, x.source_record_id, r.raw_record_id, :fetched_at
    FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(source_record_id text, payload_sha256 text)
    JOIN raw.source_records r
      ON r.source = :source
     AND r.source_record_id = x.source_record_id
     AND r.payload_sha256 = x.payload_sha256
    """
)


def _distress_parcel_ids(engine: Engine, run: Run) -> list[str]:
    with engine.connect() as conn:
        complete = conn.execute(
            text(
                "SELECT count(*) FROM ops.source_extracts WHERE run_id = :run_id AND source = ANY(:s)"
            ),
            {"run_id": run.run_id, "s": list(DISTRESS_SOURCES)},
        ).scalar_one()
        if complete != len(DISTRESS_SOURCES):
            raise ExtractPrerequisiteError(
                "parcels are extracted for the parcels referenced by tax_sales and foreclosures; "
                "extract those sources for this run first"
            )
        rows = conn.execute(
            text(
                """
                SELECT DISTINCT staging.normalize_parcel_id(
                    coalesce(r.payload #>> '{properties,USER_PARCEL}',
                             r.payload #>> '{attributes,PARCEL_NUMBER}')) AS parcel_id
                FROM raw.extract_manifest m
                JOIN raw.source_records r USING (raw_record_id)
                WHERE m.run_id = :run_id AND m.source = ANY(:s)
                """
            ),
            {"run_id": run.run_id, "s": list(DISTRESS_SOURCES)},
        ).scalars()
        return sorted(p for p in rows if p is not None)


def _pages(
    engine: Engine, client: HttpClient, run: Run, source: str, settings: Settings
) -> Iterator[list[Payload]]:
    spec = SOURCES[source]
    if source == CODE_VIOLATIONS:
        yield from socrata_pages(
            client,
            spec,
            where=socrata_where(run.as_of, VIOLATION_LOOKBACK_DAYS),
            page_size=settings.page_size,
            app_token=settings.socrata_app_token,
        )
    elif source == PARCELS:
        for where in parcel_where_clauses(_distress_parcel_ids(engine, run)):
            yield from arcgis_pages(client, spec, where=where, page_size=settings.page_size)
    else:
        yield from arcgis_pages(client, spec, page_size=settings.page_size)


def extract_source(
    engine: Engine,
    client: HttpClient,
    run: Run,
    source: str,
    settings: Settings,
    result: StepResult,
) -> None:
    spec = SOURCES[source]
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM raw.extract_manifest WHERE run_id = :run_id AND source = :source"),
            {"run_id": run.run_id, "source": source},
        )
        conn.execute(
            text("DELETE FROM ops.source_extracts WHERE run_id = :run_id AND source = :source"),
            {"run_id": run.run_id, "source": source},
        )

    seen: set[str] = set()
    fetched = duplicates = new_payloads = pages = 0
    for page in _pages(engine, client, run, source, settings):
        pages += 1
        rows: list[dict[str, Any]] = []
        for payload in page:
            fetched += 1
            digest = payload_sha256(payload)
            record_id = spec.record_id(payload) or f"nokey:{digest[:32]}"
            if record_id in seen:
                duplicates += 1  # first occurrence in page order wins; counted, not stored
                continue
            seen.add(record_id)
            rows.append(
                {"source_record_id": record_id, "payload": payload, "payload_sha256": digest}
            )
        if not rows:
            continue
        fetched_at = datetime.now(UTC)
        params = {
            "source": source,
            "run_id": run.run_id,
            "fetched_at": fetched_at,
            "rows": json.dumps(rows, ensure_ascii=False),
        }
        with engine.begin() as conn:
            new_payloads += conn.execute(_INSERT_RAW, params).rowcount
            conn.execute(_INSERT_MANIFEST, params)

    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO ops.source_extracts
                    (run_id, source, fetched, distinct_records, duplicates, new_payloads)
                VALUES (:run_id, :source, :fetched, :distinct, :duplicates, :new_payloads)
                """
            ),
            {
                "run_id": run.run_id,
                "source": source,
                "fetched": fetched,
                "distinct": len(seen),
                "duplicates": duplicates,
                "new_payloads": new_payloads,
            },
        )
    result.rows_in = fetched
    result.rows_out = len(seen)
    result.metrics.update({"pages": pages, "duplicates": duplicates, "new_payloads": new_payloads})
