# ADR 0006: Proximity on geography with GiST, not point-in-polygon

**Status:** accepted

## Decision
- Geometries are stored as `geometry(Point, 4326)`, and validated against the county bounding box by CHECK constraints and staging rules.
- Distances are computed on `geography` (WGS84 spheroid). Expression GiST indexes on `(geom::geography)` serve both `ST_DWithin` and `<->` nearest-neighbour ordering.
- Violations reach staging in Florida State Plane East (EPSG:2881, US survey feet). PostGIS reprojects them with `ST_Transform`, replacing the previous pyproj code path.

## Measured
See `docs/BENCHMARK.md`.
- On 1,000 parcels × 10,000 violations, the indexed query is about two orders of magnitude faster than a Python haversine loop.
- The unindexed query is *slower* than the Python loop, because spheroid distance is expensive. The index is what makes it fast, not the fact that it runs in SQL.
- A test asserts that the production query shape can use the index (`tests/test_spatial.py`).

## Not done
- Violations are related to parcels by distance, not by `ST_Contains` on parcel polygons. Parcel polygons (layer 216 geometry) are not fetched.
- A projected-geometry variant (EPSG:2881 with planar `ST_DWithin`) would avoid spheroid cost; it was not benchmarked.
