"""Source definitions and paged readers for ArcGIS REST and Socrata (SODA 2.x).

Each source yields *pages* of payloads. A payload is one record exactly as the API returned
it, minus the fields listed in ``pii_fields``, which are removed before anything is
persisted (data minimisation: names and phone numbers of borrowers, trustees and owners
are never needed downstream).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Literal

from wholesaler.extract.errors import SourceIncompleteError, SourceSchemaError
from wholesaler.extract.http import HttpClient
from wholesaler.parcel_id import normalize_parcel_id

Payload = dict[str, Any]

TAX_SALES = "tax_sales"
FORECLOSURES = "foreclosures"
PARCELS = "parcels"
CODE_VIOLATIONS = "code_violations"


def _attrs(payload: Payload) -> dict[str, Any]:
    """ArcGIS JSON keeps fields in ``attributes``; GeoJSON in ``properties``."""
    return payload.get("attributes") or payload.get("properties") or {}


def _tax_sale_id(p: Payload) -> str | None:
    v = _attrs(p).get("USER_TDA_NUM")
    return str(v).strip() if v not in (None, "") else None


def _foreclosure_id(p: Payload) -> str | None:
    a = _attrs(p)
    parcel, rtype, recorded = (
        a.get("PARCEL_NUMBER"),
        a.get("RECORD_TYPE_DESCRIPTION"),
        a.get("RECORDING_DATE"),
    )
    if parcel and rtype and recorded is not None:
        return f"{str(parcel).strip()}|{rtype}|{recorded}"
    # No natural key: fall back to the server object id (stable only within one publication).
    oid = a.get("OBJECTID")
    return f"objectid:{oid}" if oid is not None else None


def _parcel_id(p: Payload) -> str | None:
    v = _attrs(p).get("PARCEL")
    return str(v).strip() if v not in (None, "") else None


def _violation_id(p: Payload) -> str | None:
    v = p.get("apno")
    return str(v).strip() if v not in (None, "") else None


@dataclass(frozen=True)
class SourceSpec:
    name: str
    kind: Literal["arcgis", "socrata"]
    url: str
    record_id: Callable[[Payload], str | None]
    params: dict[str, str] = field(default_factory=dict)
    pii_fields: frozenset[str] = frozenset()
    geojson: bool = False
    return_geometry: bool = True


SOURCES: dict[str, SourceSpec] = {
    TAX_SALES: SourceSpec(
        name=TAX_SALES,
        kind="arcgis",
        url="https://services1.arcgis.com/0U8EQ1FrumPeIqDb/arcgis/rest/services/Tax_Sale_Data/FeatureServer/0/query",
        record_id=_tax_sale_id,
        params={"outFields": "OBJECTID,USER_TDA_NUM,USER_Sale_Date,USER_Deed_Status,USER_PARCEL"},
        geojson=True,
    ),
    FORECLOSURES: SourceSpec(
        name=FORECLOSURES,
        kind="arcgis",
        url="https://ocgis4.ocfl.net/arcgis/rest/services/Public_Dynamic/MapServer/44/query",
        record_id=_foreclosure_id,
        params={
            "outFields": (
                "OBJECTID,PARCEL_NUMBER,SITUS_ADDRESS,SITUS_CITY,SITUS_ZIP,RECORD_TYPE_DESCRIPTION,"
                "PROPERTY_TYPE,RECORDING_DATE,ENTERED_DATE,AUCTION_DATE,DEFAULT_AMOUNT,OPENING_BID,"
                "LENDER_NAME,YEAR"
            )
        },
        pii_fields=frozenset({"BORROWERS_NAME", "TRUSTEE_NAME", "LENDER_PHONE"}),
    ),
    PARCELS: SourceSpec(
        name=PARCELS,
        kind="arcgis",
        url="https://ocgis4.ocfl.net/arcgis/rest/services/Public_Dynamic/MapServer/216/query",
        record_id=_parcel_id,
        params={
            "outFields": (
                "OBJECTID,PARCEL,SITUS,SITUS_CITY,SITUS_ZIP,LAND_MKT,BLDG_MKT,XFOB_MKT,TOTAL_MKT,"
                "TOTAL_ASSD,TAXABLE,TAXES,LIVING_AREA,ACREAGE,AYB,ZONING_CODE,LATITUDE,LONGITUDE"
            )
        },
        # Layer 216 geometry is the parcel polygon; the point comes from LATITUDE/LONGITUDE.
        return_geometry=False,
        pii_fields=frozenset({"NAME1", "NAME2", "MAILING_ADDRESS"}),
    ),
    CODE_VIOLATIONS: SourceSpec(
        name=CODE_VIOLATIONS,
        kind="socrata",
        url="https://data.cityoforlando.net/resource/k6e8-nw6w.json",
        record_id=_violation_id,
        params={"$select": "apno,casetype,casedt,caseinfostatus,gpsx,gpsy,derived_address"},
    ),
}

DISTRESS_SOURCES = (TAX_SALES, FORECLOSURES)
ALL_SOURCES = (TAX_SALES, FORECLOSURES, CODE_VIOLATIONS, PARCELS)


def strip_pii(spec: SourceSpec, payload: Payload) -> Payload:
    if not spec.pii_fields:
        return payload
    out = dict(payload)
    for container in ("attributes", "properties"):
        if isinstance(out.get(container), dict):
            out[container] = {k: v for k, v in out[container].items() if k not in spec.pii_fields}
    for k in spec.pii_fields:
        out.pop(k, None)
    return out


# --------------------------------------------------------------------------- ArcGIS


def _arcgis_check(source: str, body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise SourceSchemaError(source, f"expected JSON object, got {type(body).__name__}")
    if "error" in body:
        raise SourceSchemaError(source, f"ArcGIS error payload: {body['error']}")
    return body


def arcgis_pages(
    client: HttpClient, spec: SourceSpec, *, where: str = "1=1", page_size: int = 1000
) -> Iterator[list[Payload]]:
    """Page through an ArcGIS query endpoint with resultOffset and reconcile against the count."""
    count_body = _arcgis_check(
        spec.name,
        client.get_json(
            spec.name, spec.url, {"where": where, "returnCountOnly": "true", "f": "json"}
        ),
    )
    if not isinstance(count_body.get("count"), int):
        raise SourceSchemaError(spec.name, f"count query returned {count_body!r}")
    expected = count_body["count"]

    fetched = 0
    offset = 0
    while True:
        params = {
            **spec.params,
            "where": where,
            "outSR": "4326",
            "returnGeometry": "true" if spec.return_geometry else "false",
            "orderByFields": "OBJECTID ASC",
            "resultOffset": str(offset),
            "resultRecordCount": str(page_size),
            "f": "geojson" if spec.geojson else "json",
        }
        body = _arcgis_check(spec.name, client.get_json(spec.name, spec.url, params))
        features = body.get("features")
        if not isinstance(features, list):
            raise SourceSchemaError(spec.name, "response has no 'features' list")
        exceeded = bool(
            body.get("exceededTransferLimit")
            or (body.get("properties") or {}).get("exceededTransferLimit")
        )
        if features:
            yield [strip_pii(spec, f) for f in features]
        fetched += len(features)
        offset += len(features)
        if not features or not exceeded:
            break

    if fetched != expected:
        raise SourceIncompleteError(
            spec.name, f"server reported {expected} records, fetched {fetched}"
        )


def parcel_where_clauses(parcel_ids: Sequence[str], chunk_size: int = 100) -> Iterator[str]:
    """``PARCEL IN (...)`` clauses. IDs are re-validated so nothing unvalidated reaches the query."""
    valid = sorted({p for p in parcel_ids if normalize_parcel_id(p) == p})
    for i in range(0, len(valid), chunk_size):
        chunk = valid[i : i + chunk_size]
        yield "PARCEL IN (" + ",".join(f"'{p}'" for p in chunk) + ")"


# --------------------------------------------------------------------------- Socrata


def socrata_where(as_of: date, lookback_days: int) -> str:
    start = as_of - timedelta(days=lookback_days)
    return f"casedt >= '{start.isoformat()}T00:00:00' AND casedt < '{(as_of + timedelta(days=1)).isoformat()}T00:00:00'"


def socrata_pages(
    client: HttpClient,
    spec: SourceSpec,
    *,
    where: str,
    page_size: int = 1000,
    app_token: str | None = None,
) -> Iterator[list[Payload]]:
    """Page with $limit/$offset ordered by the system ``:id`` so pages are stable."""
    extra = {"$$app_token": app_token} if app_token else {}
    count_body = client.get_json(
        spec.name, spec.url, {"$select": "count(*) AS n", "$where": where, **extra}
    )
    try:
        expected = int(count_body[0]["n"])
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise SourceSchemaError(spec.name, f"count query returned {count_body!r}") from exc

    fetched = 0
    offset = 0
    while True:
        params = {
            **spec.params,
            "$where": where,
            "$order": ":id",
            "$limit": str(page_size),
            "$offset": str(offset),
            **extra,
        }
        body = client.get_json(spec.name, spec.url, params)
        if not isinstance(body, list):
            raise SourceSchemaError(spec.name, f"expected JSON array, got {type(body).__name__}")
        if body:
            yield [strip_pii(spec, r) for r in body]
        fetched += len(body)
        offset += len(body)
        if len(body) < page_size:
            break

    if fetched != expected:
        raise SourceIncompleteError(
            spec.name, f"server reported {expected} records, fetched {fetched}"
        )
