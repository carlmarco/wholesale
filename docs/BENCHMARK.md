# Proximity benchmark
Generated 2026-12-11 15:15 UTC by `scripts/benchmark_proximity.py`.

Hardware: Intel(R) Xeon(R) Processor @ 2.30GHz; 4 logical CPUs; Python 3.12.3; PostgreSQL 16.16 (Ubuntu 16.16-0ubuntu0.24.04.1); PostGIS 3.4.2.

Measured in the cloud development container used to build this repository (shared, virtualised CPU), not on dedicated hardware. Re-run locally with `make benchmark`; expect different absolute numbers.

Task: for every parcel, count violations within 402.336 m (0.25 mi) on the WGS84 spheroid. The Python baseline uses haversine on a sphere, so pairs within roughly 2 m of the radius can fall on the other side; the last column counts parcels whose result differs from `sql_gist`. `sql_no_index` is checked to be identical to `sql_gist`. Median of 3 runs for SQL; Python loop run 1×.

| size | parcels × violations | method | seconds | speed-up vs python_loop | pairs within radius | parcels differing from sql_gist |
|---|---|---|---:|---:|---:|---:|
| small | 1,000 × 10,000 | `python_loop` | 5.912 | 1× | 12,937 | 43 |
| small | 1,000 × 10,000 | `sql_no_index` | 14.005 | 0.42× | 12,954 | 0 |
| small | 1,000 × 10,000 | `sql_gist` | 0.049 | 121× | 12,954 | 0 |
| large | 10,000 × 100,000 | `sql_gist` | 4.307 | not measured | 1,292,000 | 0 |

`EXPLAIN (ANALYZE, BUFFERS)` of the indexed query at the large size:

```
Index Scan using parcel_pkey on parcel p (actual time=60.941..3005.867 rows=10000 loops=1)
  Buffers: shared hit=1830387
  SubPlan 1
    ->  Aggregate (actual time=0.294..0.294 rows=1 loops=10000)
          Buffers: shared hit=1830274
          ->  Bitmap Heap Scan on violation v (actual time=0.063..0.287 rows=129 loops=10000)
                Filter: st_dwithin((geom)::geography, (p.geom)::geography, '402.336'::double precision, true)
                Rows Removed by Filter: 63
                Heap Blocks: exact=1717423
                Buffers: shared hit=1830274
                ->  Bitmap Index Scan on violation_geom_idx (actual time=0.048..0.048 rows=192 loops=10000)
                      Index Cond: ((geom)::geography && _st_expand((p.geom)::geography, '402.336'::double precision))
                      Buffers: shared hit=112851
Planning Time: 0.161 ms
Execution Time: 3007.286 ms
```
