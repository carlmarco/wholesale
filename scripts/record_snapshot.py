"""Record a live snapshot of all four sources in fixture layout (private; never committed).

Uses the production extractor, so paging, count reconciliation, retries and PII removal
are the same as in a pipeline run. Output goes under ``private/`` (git-ignored); turn it
into committable fixtures with ``scripts/build_fixtures.py``.

    python scripts/record_snapshot.py --as-of 2026-01-15 --out private/snapshots

Not exercised in CI: the county endpoints are not reachable from there by design, and the
build environment of this repository could not reach them either. Run it locally and
inspect the output before building fixtures from it.
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

from wholesaler.config import get_settings
from wholesaler.extract.http import HttpClient
from wholesaler.extract.sources import (
    CODE_VIOLATIONS,
    FORECLOSURES,
    PARCELS,
    SOURCES,
    TAX_SALES,
    arcgis_pages,
    parcel_where_clauses,
    socrata_pages,
    socrata_where,
)
from wholesaler.logging import configure_logging
from wholesaler.parcel_id import normalize_parcel_id
from wholesaler.pipeline.extract import VIOLATION_LOOKBACK_DAYS


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", type=date.fromisoformat, required=True)
    ap.add_argument("--out", type=Path, default=Path("private/snapshots"))
    ap.add_argument("--max-parcels", type=int, default=5000, help="cap on parcel lookups")
    args = ap.parse_args()
    configure_logging("INFO", json=False)
    settings = get_settings()
    out = args.out / args.as_of.isoformat()
    out.mkdir(parents=True, exist_ok=True)

    captured: dict[str, list[dict]] = {}
    with HttpClient(
        timeout_s=settings.http_timeout_s, max_attempts=settings.http_max_attempts
    ) as client:
        for source in (TAX_SALES, FORECLOSURES):
            captured[source] = [
                r
                for page in arcgis_pages(client, SOURCES[source], page_size=settings.page_size)
                for r in page
            ]
        captured[CODE_VIOLATIONS] = [
            r
            for page in socrata_pages(
                client,
                SOURCES[CODE_VIOLATIONS],
                where=socrata_where(args.as_of, VIOLATION_LOOKBACK_DAYS),
                page_size=settings.page_size,
                app_token=settings.socrata_app_token,
            )
            for r in page
        ]
        ids = {
            normalize_parcel_id((r.get("properties") or {}).get("USER_PARCEL"))
            for r in captured[TAX_SALES]
        } | {
            normalize_parcel_id((r.get("attributes") or {}).get("PARCEL_NUMBER"))
            for r in captured[FORECLOSURES]
        }
        ids = sorted(i for i in ids if i)[: args.max_parcels]
        captured[PARCELS] = [
            r
            for where in parcel_where_clauses(ids)
            for page in arcgis_pages(
                client, SOURCES[PARCELS], where=where, page_size=settings.page_size
            )
            for r in page
        ]

    for source, records in captured.items():
        (out / f"{source}.json").write_text(
            json.dumps({"source": source, "records": records}, indent=1)
        )
        print(f"{source}: {len(records)} records -> {out / (source + '.json')}")


if __name__ == "__main__":
    main()
