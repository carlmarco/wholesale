"""Convert the November 2025 legacy captures into API-format snapshots (private, not committed).

Provenance of the committed fixtures, step 1 of 2 (step 2 is ``scripts/build_fixtures.py``).

Inputs are the parsed captures the previous scrapers wrote (purged from git history because
they contained names and phone numbers). This script:

* rebuilds the raw API payload shape each source returns (GeoJSON for tax sales, ArcGIS
  JSON for foreclosures and parcels, Socrata rows for code violations);
* **adds synthetic data**, clearly separated below:
  - parcel attributes for tax-sale parcels (the legacy capture never fetched them), copied
    from a deterministic "donor" parcel among the real captures;
  - code violations (the legacy capture of this source was empty);
  - a second snapshot day with retired, new and changed records, so snapshot diffing,
    duplicates and change detection have something to act on.

Output is written to a private directory and is then pseudonymized by build_fixtures.py.

    python scripts/fixtures/legacy_convert.py --legacy-dir <dir> --out private/snapshots
"""

from __future__ import annotations

import argparse
import copy
import json
import random
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from pyproj import Transformer

DAY1 = date(2025, 12, 1)
DAY2 = date(2025, 12, 2)
SEED = 20251201

TO_STATE_PLANE = Transformer.from_crs("EPSG:4326", "EPSG:2881", always_xy=True)


def epoch_ms(iso: str | None) -> int | None:
    if not iso:
        return None
    d = date.fromisoformat(iso)
    return int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp() * 1000)


def display_to_gis(display: str) -> str:
    sec, twp, rng, sub, blk, lot = display.split("-")
    return f"{rng}{twp}{sec}{sub}{blk}{lot}"


def load(path: Path) -> list[dict]:
    return json.loads(path.read_text())


def dedupe(records: list[dict], key: str) -> list[dict]:
    seen, out = set(), []
    for r in records:
        k = json.dumps(
            {kk: r.get(kk) for kk in (key, "recording_date", "record_type_description")},
            sort_keys=True,
        )
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def tax_sale_feature(r: dict, oid: int) -> dict:
    geometry = None
    if r.get("longitude") is not None and r.get("latitude") is not None:
        geometry = {"type": "Point", "coordinates": [r["longitude"], r["latitude"]]}
    return {
        "type": "Feature",
        "id": oid,
        "geometry": geometry,
        "properties": {
            "OBJECTID": oid,
            "USER_TDA_NUM": r["tda_number"],
            "USER_Sale_Date": r["sale_date"],
            "USER_Deed_Status": r["deed_status"],
            "USER_PARCEL": r["parcel_id"],
        },
    }


def foreclosure_feature(r: dict, oid: int) -> dict:
    geometry = None
    if r.get("longitude") is not None and r.get("latitude") is not None:
        geometry = {"x": r["longitude"], "y": r["latitude"]}
    return {
        "attributes": {
            "OBJECTID": oid,
            "PARCEL_NUMBER": r.get("parcel_number"),
            "BORROWERS_NAME": r.get("borrowers_name"),
            "TRUSTEE_NAME": r.get("trustee_name"),
            "LENDER_PHONE": r.get("lender_phone"),
            "SITUS_ADDRESS": r.get("situs_address"),
            "SITUS_CITY": r.get("situs_city"),
            "SITUS_ZIP": r.get("situs_zip"),
            "RECORD_TYPE_DESCRIPTION": r.get("record_type_description"),
            "PROPERTY_TYPE": r.get("property_type"),
            "RECORDING_DATE": epoch_ms(r.get("recording_date")),
            "ENTERED_DATE": epoch_ms(r.get("entered_date")),
            "AUCTION_DATE": epoch_ms(r.get("auction_date")),
            "DEFAULT_AMOUNT": r.get("default_amount"),
            "OPENING_BID": r.get("opening_bid"),
            "LENDER_NAME": r.get("lender_name"),
            "YEAR": r.get("year"),
        },
        "geometry": geometry,
    }


def parcel_feature(r: dict, oid: int, parcel: str | None = None) -> dict:
    return {
        "attributes": {
            "OBJECTID": oid,
            "PARCEL": parcel or r["parcel_number"],
            "NAME1": r.get("owner_name"),
            "SITUS": r.get("situs_address"),
            "SITUS_CITY": r.get("situs_city"),
            "SITUS_ZIP": r.get("situs_zip"),
            "LAND_MKT": r.get("land_mkt"),
            "BLDG_MKT": r.get("bldg_mkt"),
            "XFOB_MKT": r.get("xfob_mkt"),
            "TOTAL_MKT": r.get("total_mkt"),
            "TOTAL_ASSD": r.get("total_assd"),
            "TAXABLE": r.get("taxable"),
            "TAXES": r.get("taxes"),
            "LIVING_AREA": r.get("living_area"),
            "ACREAGE": r.get("lot_size"),
            "AYB": r.get("year_built"),
            "ZONING_CODE": r.get("property_use"),
            "LATITUDE": r.get("latitude"),
            "LONGITUDE": r.get("longitude"),
        }
    }


# --------------------------------------------------------------------------- synthetic

CASE_TYPES = ["Housing", "Lot", "Zoning", "Nuisance Abatement", "Sign", "Commercial"]
OPEN_STATUSES = ["Open", "Hearing Scheduled", "Notice Issued"]
CLOSED_STATUSES = ["Closed", "Complied"]
STREETS = [
    "W CHURCH ST",
    "N ORANGE BLVD",
    "S KIRKMAN RD",
    "W COLONIAL DR",
    "E ROBINSON ST",
    "CARTER ST",
    "MERCY DR",
    "PARRAMORE AVE",
]


def violation_row(
    rng: random.Random, n: int, lon: float, lat: float, opened: date, status: str
) -> dict:
    x, y = TO_STATE_PLANE.transform(lon, lat)
    return {
        "apno": f"CE{opened.year % 100:02d}-{n:06d}",
        "casetype": rng.choice(CASE_TYPES),
        "casedt": f"{opened.isoformat()}T00:00:00.000",
        "caseinfostatus": status,
        "gpsx": f"{x:.2f}",
        "gpsy": f"{y:.2f}",
        "derived_address": f"{rng.randint(100, 4999)} {rng.choice(STREETS)}",
    }


def synth_violations(rng: random.Random, anchors: list[tuple[float, float]], n: int) -> list[dict]:
    """Violations clustered near a subset of real distress locations inside Orlando, plus noise."""
    orlando = [(lo, la) for lo, la in anchors if -81.47 <= lo <= -81.24 and 28.43 <= la <= 28.62]
    rows = []
    for i in range(n):
        if orlando and rng.random() < 0.6:
            lo, la = rng.choice(orlando)
            lo += rng.gauss(0, 0.004)
            la += rng.gauss(0, 0.004)
        else:
            lo, la = rng.uniform(-81.46, -81.25), rng.uniform(28.44, 28.61)
        opened = DAY1 - timedelta(days=rng.randint(0, 330))
        status = rng.choice(OPEN_STATUSES) if rng.random() < 0.55 else rng.choice(CLOSED_STATUSES)
        row = violation_row(rng, 10000 + i, lo, la, opened, status)
        if rng.random() < 0.02:  # realistic defect: missing coordinates at the source
            row["gpsx"], row["gpsy"] = "0", "0"
        rows.append(row)
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--legacy-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    rng = random.Random(SEED)

    tax = load(args.legacy_dir / "test_dir_tax_sales.json") + load(
        args.legacy_dir / "data_test_tax_sales.json"
    )
    tax = list({r["tda_number"]: r for r in tax}.values())
    fc = load(args.legacy_dir / "test_dir_foreclosures.json") + load(
        args.legacy_dir / "data_test_foreclosures.json"
    )
    fc = dedupe(fc, "parcel_number")
    parcels = list(
        {
            r["parcel_number"]: r for r in load(args.legacy_dir / "data_test_properties.json")
        }.values()
    )

    tax_features = [
        tax_sale_feature(r, i + 1) for i, r in enumerate(sorted(tax, key=lambda r: r["tda_number"]))
    ]
    fc_features = [foreclosure_feature(r, i + 1) for i, r in enumerate(fc)]
    parcel_features = [parcel_feature(r, i + 1) for i, r in enumerate(parcels)]

    # Synthetic: parcel attributes for tax-sale parcels, from a deterministic donor.
    known = {p["parcel_number"] for p in parcels}
    oid = len(parcel_features)
    for r in sorted(tax, key=lambda r: r["tda_number"]):
        gis = display_to_gis(r["parcel_id"])
        if gis in known:
            continue
        known.add(gis)
        donor = dict(parcels[rng.randrange(len(parcels))])
        donor["latitude"], donor["longitude"] = r.get("latitude"), r.get("longitude")
        oid += 1
        parcel_features.append(parcel_feature(donor, oid, parcel=gis))

    anchors = [(r["longitude"], r["latitude"]) for r in fc + tax if r.get("longitude")]
    violations = synth_violations(rng, anchors, 600)

    day1 = {
        "tax_sales": tax_features,
        "foreclosures": fc_features,
        "parcels": parcel_features,
        "code_violations": violations,
    }

    # Synthetic day 2: retire, add, change and duplicate records.
    day2 = copy.deepcopy(day1)
    day2["tax_sales"] = day2["tax_sales"][2:]  # 2 applications redeemed
    active = [f for f in day2["tax_sales"] if f["properties"]["USER_Deed_Status"] == "Active Sale"]
    if active:
        active[0]["properties"]["USER_Deed_Status"] = "Lands Available"  # 1 status change
    with_parcel = [f for f in day2["foreclosures"] if f["attributes"]["PARCEL_NUMBER"]]
    retired = {id(f) for f in with_parcel[:3]}
    day2["foreclosures"] = [f for f in day2["foreclosures"] if id(f) not in retired]  # 3 dismissed
    next_oid = max(f["attributes"]["OBJECTID"] for f in day2["foreclosures"]) + 1
    for i, base in enumerate(with_parcel[10:12]):  # 2 new filings
        new = copy.deepcopy(base)
        new["attributes"]["OBJECTID"] = next_oid + i
        new["attributes"]["RECORD_TYPE_DESCRIPTION"] = "Notice of Foreclosure"
        new["attributes"]["RECORDING_DATE"] = epoch_ms((DAY2 - timedelta(days=1)).isoformat())
        new["attributes"]["AUCTION_DATE"] = epoch_ms((DAY2 + timedelta(days=45)).isoformat())
        day2["foreclosures"].append(new)
    day2["foreclosures"].append(copy.deepcopy(day2["foreclosures"][5]))  # 1 duplicate row
    closed = 0
    for v in day2["code_violations"]:
        if v["caseinfostatus"] in OPEN_STATUSES and closed < 10:
            v["caseinfostatus"] = "Closed"
            closed += 1
    for i in range(15):
        lo, la = rng.choice(anchors)
        if not (-81.47 <= lo <= -81.24 and 28.43 <= la <= 28.62):
            lo, la = rng.uniform(-81.46, -81.25), rng.uniform(28.44, 28.61)
        day2["code_violations"].append(violation_row(rng, 20000 + i, lo, la, DAY2, "Open"))

    for day, data in ((DAY1, day1), (DAY2, day2)):
        d = args.out / day.isoformat()
        d.mkdir(parents=True, exist_ok=True)
        for source, records in data.items():
            (d / f"{source}.json").write_text(
                json.dumps({"source": source, "records": records}, indent=1)
            )
        print(day, {k: len(v) for k, v in data.items()})


if __name__ == "__main__":
    main()
