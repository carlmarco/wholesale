"""Replay committed source snapshots through the real HTTP client.

``FixtureTransport`` is an ``httpx`` transport: the extraction code, paging, count
reconciliation, retries and PII stripping all run unchanged; only the network is replaced.

Layout::

    <fixtures_dir>/<YYYY-MM-DD>/<source>.json   {"source": ..., "records": [<API payload>, ...]}

For ``--as-of D`` the newest snapshot dated on or before ``D`` is used.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from wholesaler.extract.sources import SOURCES, SourceSpec

_IN_CLAUSE = re.compile(r"^PARCEL IN \((.*)\)$")
_CASEDT = re.compile(r"casedt >= '([^']+)' AND casedt < '([^']+)'")


class SnapshotNotFoundError(LookupError):
    pass


def resolve_snapshot_dir(fixtures_dir: Path, as_of: date) -> Path:
    candidates = (
        sorted(
            p
            for p in fixtures_dir.iterdir()
            if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.name)
        )
        if fixtures_dir.exists()
        else []
    )
    eligible = [p for p in candidates if date.fromisoformat(p.name) <= as_of]
    if not eligible:
        raise SnapshotNotFoundError(f"no snapshot in {fixtures_dir} dated on or before {as_of}")
    return eligible[-1]


def _attrs(r: dict[str, Any]) -> dict[str, Any]:
    return r.get("attributes") or r.get("properties") or {}


class FixtureTransport(httpx.BaseTransport):
    def __init__(
        self,
        snapshot_dir: Path,
        *,
        before_request: Callable[[httpx.Request], httpx.Response | None] | None = None,
    ) -> None:
        self.snapshot_dir = snapshot_dir
        self.before_request = before_request
        self.requests: list[httpx.Request] = []
        self._by_endpoint: dict[tuple[str, str], SourceSpec] = {}
        for spec in SOURCES.values():
            parts = urlsplit(spec.url)
            self._by_endpoint[(parts.netloc, parts.path)] = spec
        self._cache: dict[str, list[dict[str, Any]]] = {}

    def _records(self, source: str) -> list[dict[str, Any]]:
        if source not in self._cache:
            path = self.snapshot_dir / f"{source}.json"
            if not path.exists():
                self._cache[source] = []
            else:
                self._cache[source] = json.loads(path.read_text())["records"]
        return self._cache[source]

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.before_request is not None:
            injected = self.before_request(request)
            if injected is not None:
                return injected
        spec = self._by_endpoint.get((request.url.host, request.url.path))
        if spec is None:
            return httpx.Response(404, json={"error": "unknown fixture endpoint"})
        params = dict(request.url.params)
        if spec.kind == "arcgis":
            return self._arcgis(spec, params)
        return self._socrata(spec, params)

    def _arcgis(self, spec: SourceSpec, params: dict[str, str]) -> httpx.Response:
        records = sorted(self._records(spec.name), key=lambda r: _attrs(r).get("OBJECTID", 0))
        where = params.get("where", "1=1")
        if where != "1=1":
            m = _IN_CLAUSE.match(where)
            if not m:
                return httpx.Response(
                    200, json={"error": {"code": 400, "message": f"unsupported where {where!r}"}}
                )
            wanted = {v.strip().strip("'") for v in m.group(1).split(",")}
            records = [r for r in records if str(_attrs(r).get("PARCEL")) in wanted]
        if params.get("returnCountOnly") == "true":
            return httpx.Response(200, json={"count": len(records)})
        offset = int(params.get("resultOffset", 0))
        limit = int(params.get("resultRecordCount", 1000))
        page = records[offset : offset + limit]
        exceeded = offset + limit < len(records)
        if params.get("f") == "geojson":
            body = (
                {
                    "type": "FeatureCollection",
                    "features": page,
                    "properties": {"exceededTransferLimit": exceeded},
                }
                if exceeded
                else {"type": "FeatureCollection", "features": page}
            )
        else:
            body = {"features": page, "exceededTransferLimit": exceeded}
        return httpx.Response(200, json=body)

    def _socrata(self, spec: SourceSpec, params: dict[str, str]) -> httpx.Response:
        records = self._records(spec.name)
        m = _CASEDT.search(params.get("$where", ""))
        if m:
            lo, hi = m.groups()
            records = [r for r in records if lo <= str(r.get("casedt", "")) < hi]
        if "count(*)" in params.get("$select", ""):
            return httpx.Response(200, json=[{"n": str(len(records))}])
        offset = int(params.get("$offset", 0))
        limit = int(params.get("$limit", 1000))
        return httpx.Response(200, json=records[offset : offset + limit])
