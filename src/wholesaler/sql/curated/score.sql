-- Heuristic lead score per parcel with at least one current distress event.
-- This is a transparent ranking rule, not a predictive model: there are no outcome labels.
--
--   tax_deed                35 active tax deed sale, 25 any other current tax deed application
--   foreclosure             25 any current foreclosure filing
--   auction_within_90d      10 a foreclosure auction scheduled in (as_of, as_of + 90 days]
--   stacked_distress        10 both a tax deed application and a foreclosure filing
--   open_violations_nearby   4 per open code violation within the radius, capped at 20
--
-- Tiers: A >= 60, B >= 40, C >= 20, D otherwise. Maximum score is 100.
DELETE FROM curated.lead_score_daily WHERE as_of_date = :as_of;

INSERT INTO curated.lead_score_daily (parcel_id, as_of_date, score, tier, components)
WITH ev AS (
    SELECT parcel_id,
           bool_or(source = 'tax_sales' AND status = 'Active Sale') AS tax_active,
           bool_or(source = 'tax_sales')                           AS tax_any,
           bool_or(source = 'foreclosures')                        AS fc_any,
           bool_or(source = 'foreclosures'
                   AND scheduled_date >  CAST(:as_of AS date)
                   AND scheduled_date <= CAST(:as_of AS date) + 90) AS auction_soon
    FROM curated.fct_distress_event
    WHERE is_current
    GROUP BY parcel_id
),
c AS (
    SELECT ev.parcel_id,
           CASE WHEN tax_active THEN 35 WHEN tax_any THEN 25 ELSE 0 END  AS tax_deed,
           CASE WHEN fc_any THEN 25 ELSE 0 END                           AS foreclosure,
           CASE WHEN auction_soon THEN 10 ELSE 0 END                     AS auction_within_90d,
           CASE WHEN tax_any AND fc_any THEN 10 ELSE 0 END               AS stacked_distress,
           least(coalesce(px.n_open_violations, 0), 5) * 4               AS open_violations_nearby
    FROM ev
    LEFT JOIN curated.parcel_violation_proximity px
           ON px.parcel_id = ev.parcel_id AND px.as_of_date = CAST(:as_of AS date)
),
s AS (
    SELECT *, tax_deed + foreclosure + auction_within_90d + stacked_distress + open_violations_nearby AS total
    FROM c
)
SELECT parcel_id,
       CAST(:as_of AS date),
       total,
       CASE WHEN total >= 60 THEN 'A' WHEN total >= 40 THEN 'B' WHEN total >= 20 THEN 'C' ELSE 'D' END,
       jsonb_build_object(
           'tax_deed', tax_deed,
           'foreclosure', foreclosure,
           'auction_within_90d', auction_within_90d,
           'stacked_distress', stacked_distress,
           'open_violations_nearby', open_violations_nearby)
FROM s;
