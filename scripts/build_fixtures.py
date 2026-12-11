"""Pseudonymize API-format snapshots into committed test fixtures.

Provenance step 2 of 2 (see docs/data/PSEUDONYMIZATION.md). Input is a snapshot directory
in the same layout as ``tests/fixtures/snapshots`` (from ``scripts/record_snapshot.py`` or
``scripts/fixtures/legacy_convert.py``). Output is safe to commit.

Transformations are keyed with HMAC-SHA256 so they are consistent across sources and days
(the same real parcel maps to the same fake parcel everywhere) but cannot be reversed or
recomputed without the key. The key is read from ``PSEUDONYMIZATION_KEY`` and is never
committed.

    PSEUDONYMIZATION_KEY=... python scripts/build_fixtures.py --src private/snapshots \
        --dst tests/fixtures/snapshots
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from wholesaler.parcel_id import normalize_parcel_id

EARTH_M_PER_DEG_LAT = 111_320.0


class Pseudonymizer:
    def __init__(self, key: bytes):
        self.key = key
        self._parcels: dict[str, str] = {}
        self._used: set[str] = set()

    def _h(self, label: str, value: str) -> int:
        return int.from_bytes(
            hmac.new(self.key, f"{label}\x00{value}".encode(), hashlib.sha256).digest()[:8], "big"
        )

    def unit(self, label: str, value: str) -> float:
        return self._h(label, value) / 2**64

    # Parcel: keep the PLSS section/township/range (about one square mile of location, needed
    # for parcel-ID validation), replace subdivision/block/lot.
    def parcel(self, gis_id: str) -> str:
        if gis_id not in self._parcels:
            counter = 0
            while True:
                tail = f"{self._h('parcel', f'{gis_id}:{counter}') % 10**9:09d}"
                candidate = gis_id[:6] + tail
                if candidate not in self._used:
                    break
                counter += 1
            self._used.add(candidate)
            self._parcels[gis_id] = candidate
        return self._parcels[gis_id]

    def display_parcel(self, display_id: str) -> str:
        gis = normalize_parcel_id(display_id)
        if gis is None:
            return display_id
        p = self.parcel(gis)
        rng, twp, sec = p[0:2], p[2:4], p[4:6]
        return f"{sec}-{twp}-{rng}-{p[6:10]}-{p[10:12]}-{p[12:15]}"

    # Location: one consistent offset per parcel, 100-250 m in a keyed direction.
    def jitter(self, key: str, lon: float, lat: float) -> tuple[float, float]:
        bearing = 2 * math.pi * self.unit("bearing", key)
        dist = 100 + 150 * self.unit("dist", key)
        dlat = dist * math.cos(bearing) / EARTH_M_PER_DEG_LAT
        dlon = dist * math.sin(bearing) / (EARTH_M_PER_DEG_LAT * math.cos(math.radians(lat)))
        return round(lon + dlon, 6), round(lat + dlat, 6)

    def street_number(self, address: str | None, key: str) -> str | None:
        if not address:
            return address
        m = re.match(r"^\s*(\d+)\s+(.*)$", address)
        if not m:
            return address
        return f"{100 + self._h('street', key) % 9900} {m.group(2)}"

    def scale(self, value: Any, key: str, field: str) -> Any:
        if not isinstance(value, (int, float)) or value == 0:
            return value
        factor = 0.9 + 0.2 * self.unit(f"scale:{field}", key)
        return round(value * factor, -1) if abs(value) >= 100 else round(value * factor, 2)

    def tda(self, tda: str) -> str:
        m = re.match(r"^(\d{4})-(\d+)$", tda or "")
        if not m:
            return tda
        return f"{m.group(1)}-{1000 + self._h('tda', tda) % 9000}"

    def synthetic(self, kind: str, value: str | None) -> str | None:
        if value in (None, ""):
            return value
        return f"SYNTHETIC {kind.upper()} {self._h(kind, value) % 10000:04d}"


def pseudonymize_day(p: Pseudonymizer, src: Path, dst: Path) -> dict[str, int]:
    dst.mkdir(parents=True, exist_ok=True)
    counts = {}
    for path in sorted(src.glob("*.json")):
        doc = json.loads(path.read_text())
        source, records = doc["source"], doc["records"]
        out = [transform(p, source, r) for r in records]
        (dst / path.name).write_text(
            json.dumps({"source": source, "records": out}, indent=1, sort_keys=True) + "\n"
        )
        counts[source] = len(out)
    return counts


def transform(p: Pseudonymizer, source: str, r: dict) -> dict:
    r = json.loads(json.dumps(r))
    if source == "tax_sales":
        a = r["properties"]
        real = normalize_parcel_id(a.get("USER_PARCEL"))
        a["USER_PARCEL"] = p.display_parcel(a["USER_PARCEL"]) if real else a.get("USER_PARCEL")
        a["USER_TDA_NUM"] = p.tda(a.get("USER_TDA_NUM"))
        g = r.get("geometry")
        if g and g.get("coordinates"):
            g["coordinates"] = list(p.jitter(real or a["USER_TDA_NUM"], *g["coordinates"]))
    elif source == "foreclosures":
        a = r["attributes"]
        real = normalize_parcel_id(a.get("PARCEL_NUMBER"))
        key = real or str(a.get("OBJECTID"))
        if real:
            a["PARCEL_NUMBER"] = p.parcel(real)
        a["SITUS_ADDRESS"] = p.street_number(a.get("SITUS_ADDRESS"), key)
        a["BORROWERS_NAME"] = p.synthetic("borrower", a.get("BORROWERS_NAME"))
        a["TRUSTEE_NAME"] = p.synthetic("trustee", a.get("TRUSTEE_NAME"))
        a["LENDER_PHONE"] = None
        a["DEFAULT_AMOUNT"] = p.scale(a.get("DEFAULT_AMOUNT"), key, "default")
        a["OPENING_BID"] = p.scale(a.get("OPENING_BID"), key, "bid")
        g = r.get("geometry")
        if g and g.get("x") is not None:
            g["x"], g["y"] = p.jitter(key, g["x"], g["y"])
    elif source == "parcels":
        a = r["attributes"]
        real = normalize_parcel_id(a.get("PARCEL"))
        key = real or str(a.get("OBJECTID"))
        if real:
            a["PARCEL"] = p.parcel(real)
        a["SITUS"] = p.street_number(a.get("SITUS"), key)
        for f in ("NAME1", "NAME2"):
            if f in a:
                a[f] = p.synthetic("owner", a.get(f))
        for f in (
            "LAND_MKT",
            "BLDG_MKT",
            "XFOB_MKT",
            "TOTAL_MKT",
            "TOTAL_ASSD",
            "TAXABLE",
            "TAXES",
        ):
            a[f] = p.scale(a.get(f), key, "value")  # one factor per parcel keeps totals consistent
        if a.get("LONGITUDE") is not None and a.get("LATITUDE") is not None:
            a["LONGITUDE"], a["LATITUDE"] = p.jitter(key, a["LONGITUDE"], a["LATITUDE"])
    elif source == "code_violations":
        r["derived_address"] = p.street_number(r.get("derived_address"), r.get("apno", ""))
    return r


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", type=Path, required=True)
    ap.add_argument("--dst", type=Path, required=True)
    args = ap.parse_args()
    key = os.environ.get("PSEUDONYMIZATION_KEY")
    if not key or len(key) < 32:
        sys.exit("PSEUDONYMIZATION_KEY must be set (>= 32 characters) and must never be committed")
    p = Pseudonymizer(key.encode())
    for day in sorted(d for d in args.src.iterdir() if d.is_dir()):
        print(day.name, pseudonymize_day(p, day, args.dst / day.name))


if __name__ == "__main__":
    main()
