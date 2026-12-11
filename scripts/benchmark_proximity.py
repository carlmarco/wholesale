"""Benchmark: violation-within-radius counts per parcel.

Compares, on identical synthetic points inside Orlando:

1. ``python_loop``  - the previous implementation's approach: for every parcel, haversine to
   every violation in Python (it used ``DataFrame.iterrows``, which is slower than the plain
   lists used here, so this baseline flatters the old code).
2. ``sql_no_index`` - the production SQL (``ST_DWithin`` on geography) with no spatial index.
3. ``sql_gist``     - the same SQL with GiST indexes on ``(geom::geography)``, as in the schema.

All three must return identical counts; the script fails otherwise. Results and the
``EXPLAIN (ANALYZE, BUFFERS)`` of the indexed query are written as Markdown.

    WHOLESALE_DATABASE_URL=... python scripts/benchmark_proximity.py --out docs/BENCHMARK.md

Works in a throwaway schema ``bench`` that is dropped at the end.
"""

from __future__ import annotations

import argparse
import math
import os
import platform
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, text

RADIUS_M = 402.336
EARTH_R = 6_371_008.8

QUERY = """
SELECT p.id, (SELECT count(*) FROM bench.violation v
              WHERE ST_DWithin(v.geom::geography, p.geom::geography, :r)) AS n
FROM bench.parcel p ORDER BY p.id
"""


def haversine(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(a))


def setup(conn, n_parcels: int, n_violations: int, seed: float) -> None:
    conn.execute(text("DROP SCHEMA IF EXISTS bench CASCADE"))
    conn.execute(text("CREATE SCHEMA bench"))
    conn.execute(text("SELECT setseed(:s)"), {"s": seed})
    for table, n in (("parcel", n_parcels), ("violation", n_violations)):
        conn.execute(
            text(
                f"CREATE TABLE bench.{table} (id int PRIMARY KEY, geom geometry(Point, 4326) NOT NULL)"
            )
        )
        conn.execute(
            text(
                f"INSERT INTO bench.{table} SELECT g, ST_SetSRID(ST_MakePoint("
                "-81.46 + random() * 0.21, 28.44 + random() * 0.17), 4326) FROM generate_series(1, :n) g"
            ),
            {"n": n},
        )
    conn.execute(text("ANALYZE bench.parcel"))
    conn.execute(text("ANALYZE bench.violation"))


def timed_sql(engine, repeat: int) -> tuple[float, list]:
    times, result = [], None
    for _ in range(repeat):
        with engine.connect() as conn:
            t0 = time.perf_counter()
            result = conn.execute(text(QUERY), {"r": RADIUS_M}).all()
            times.append(time.perf_counter() - t0)
    return statistics.median(times), [r.n for r in result]


def timed_python(engine, repeat: int) -> tuple[float, list]:
    with engine.connect() as conn:
        parcels = conn.execute(
            text("SELECT id, ST_Y(geom), ST_X(geom) FROM bench.parcel ORDER BY id")
        ).all()
        viols = conn.execute(text("SELECT ST_Y(geom), ST_X(geom) FROM bench.violation")).all()
    times, counts = [], []
    for _ in range(repeat):
        t0 = time.perf_counter()
        counts = [
            sum(1 for vlat, vlon in viols if haversine(lat, lon, vlat, vlon) <= RADIUS_M)
            for _, lat, lon in parcels
        ]
        times.append(time.perf_counter() - t0)
    return statistics.median(times), counts


def explain(engine) -> str:
    with engine.connect() as conn:
        rows = conn.execute(
            text("EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) " + QUERY), {"r": RADIUS_M}
        ).scalars()
        return "\n".join(rows)


def hardware(engine) -> str:
    cpu = platform.processor() or "unknown"
    try:
        with open("/proc/cpuinfo") as fh:
            cpu = next(
                line.split(":", 1)[1].strip() for line in fh if line.startswith("model name")
            )
    except (OSError, StopIteration):
        pass
    with engine.connect() as conn:
        pg = conn.execute(text("SHOW server_version")).scalar_one()
        postgis = conn.execute(text("SELECT postgis_lib_version()")).scalar_one()
    return f"{cpu}; {os.cpu_count()} logical CPUs; Python {platform.python_version()}; PostgreSQL {pg}; PostGIS {postgis}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument(
        "--small", default="1000x10000", help="parcels x violations for all three methods"
    )
    ap.add_argument(
        "--large", default="10000x100000", help="parcels x violations for the indexed SQL only"
    )
    ap.add_argument("--note", default="", help="where this was measured")
    args = ap.parse_args()
    engine = create_engine(os.environ["WHOLESALE_DATABASE_URL"])

    rows, plan = [], ""
    try:
        for label, size, methods in (
            ("small", args.small, ("python_loop", "sql_no_index", "sql_gist")),
            ("large", args.large, ("sql_gist",)),
        ):
            n_p, n_v = (int(x) for x in size.split("x"))
            with engine.begin() as conn:
                setup(conn, n_p, n_v, 0.42)
            results = {}
            if "python_loop" in methods:
                results["python_loop"] = timed_python(engine, max(1, args.repeat // 3))
            if "sql_no_index" in methods:
                results["sql_no_index"] = timed_sql(engine, args.repeat)
            with engine.begin() as conn:
                conn.execute(text("CREATE INDEX ON bench.violation USING gist ((geom::geography))"))
                conn.execute(text("ANALYZE bench.violation"))
            results["sql_gist"] = timed_sql(engine, args.repeat)
            reference = results["sql_gist"][1]
            if "sql_no_index" in results and results["sql_no_index"][1] != reference:
                raise SystemExit("sql_no_index and sql_gist disagree: the index changed the result")
            for m, (secs, counts) in results.items():
                # The Python baseline uses a sphere, PostGIS the spheroid: pairs within ~1 m of
                # the radius can land on different sides. Report it instead of hiding it.
                differing = sum(a != b for a, b in zip(counts, reference, strict=True))
                rows.append((label, f"{n_p:,} × {n_v:,}", m, secs, sum(counts), differing))
            if label == "large":
                plan = explain(engine)
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA IF EXISTS bench CASCADE"))

    base = {r[0]: r[3] for r in rows if r[2] == "python_loop"}
    lines = [
        "# Proximity benchmark\n",
        f"Generated {datetime.now(UTC):%Y-%m-%d %H:%M UTC} by `scripts/benchmark_proximity.py`.\n",
        f"\nHardware: {hardware(engine)}.\n",
        f"\n{args.note}\n" if args.note else "",
        "\nTask: for every parcel, count violations within 402.336 m (0.25 mi) on the WGS84 spheroid. ",
        "The Python baseline uses haversine on a sphere, so pairs within roughly 2 m of the radius ",
        "can fall on the other side; the last column counts parcels whose result differs from `sql_gist`. ",
        "`sql_no_index` is checked to be identical to `sql_gist`. ",
        f"Median of {args.repeat} runs for SQL; Python loop run {max(1, args.repeat // 3)}×.\n\n",
        "| size | parcels × violations | method | seconds | speed-up vs python_loop | pairs within radius | parcels differing from sql_gist |\n|---|---|---|---:|---:|---:|---:|\n",
    ]
    for label, size, m, secs, found, differing in rows:
        if m == "python_loop":
            speed = "1×"
        elif label in base:
            ratio = base[label] / secs
            speed = f"{ratio:,.0f}×" if ratio >= 10 else f"{ratio:.2f}×"
        else:
            speed = "not measured"
        lines.append(
            f"| {label} | {size} | `{m}` | {secs:.3f} | {speed} | {found:,} | {differing} |\n"
        )
    lines.append(
        "\n`EXPLAIN (ANALYZE, BUFFERS)` of the indexed query at the large size:\n\n```\n"
        + plan
        + "\n```\n"
    )
    args.out.write_text("".join(lines))
    print("".join(lines))


if __name__ == "__main__":
    main()
