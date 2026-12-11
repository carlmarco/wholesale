-- Violation proximity per parcel for one as_of_date, recomputed in one statement.
-- Distances are on the WGS84 spheroid (geography). Both sides have a GiST index on
-- (geom::geography), which serves ST_DWithin and the <-> nearest-neighbour ordering.
DELETE FROM curated.parcel_violation_proximity WHERE as_of_date = :as_of;

INSERT INTO curated.parcel_violation_proximity
    (parcel_id, as_of_date, radius_m, n_violations, n_open_violations, nearest_case_id, nearest_violation_m)
SELECT p.parcel_id,
       CAST(:as_of AS date),
       :radius_m,
       w.n_violations,
       w.n_open_violations,
       nn.case_id,
       round(nn.distance_m::numeric, 1)
FROM curated.dim_parcel p
CROSS JOIN LATERAL (
    SELECT count(*)                          AS n_violations,
           count(*) FILTER (WHERE v.is_open) AS n_open_violations
    FROM curated.code_violation v
    WHERE v.is_current
      AND v.opened_date <= CAST(:as_of AS date)
      AND ST_DWithin(v.geom::geography, p.geom::geography, :radius_m)
) w
LEFT JOIN LATERAL (
    SELECT v.case_id, ST_Distance(v.geom::geography, p.geom::geography) AS distance_m
    FROM curated.code_violation v
    WHERE v.is_current
      AND v.opened_date <= CAST(:as_of AS date)
    ORDER BY v.geom::geography <-> p.geom::geography
    LIMIT 1
) nn ON true
WHERE p.geom IS NOT NULL;
