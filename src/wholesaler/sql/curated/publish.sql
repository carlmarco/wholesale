-- Publish one run's staging data to the curated layer. Runs in a single transaction
-- (with an advisory lock and watermark check taken by the caller).

-- 1. Parcel candidates with survivorship applied within the run.
--    address: parcels > latest foreclosure filing;  point: parcels > foreclosure > tax sale;
--    valuation and building attributes: parcels only.
CREATE TEMP TABLE _parcel ON COMMIT DROP AS
WITH ids AS (
    SELECT parcel_id FROM staging.stg_parcels      WHERE run_id = :run_id
    UNION
    SELECT parcel_id FROM staging.stg_foreclosures WHERE run_id = :run_id
    UNION
    SELECT parcel_id FROM staging.stg_tax_sales    WHERE run_id = :run_id
),
fc_addr AS (
    SELECT DISTINCT ON (parcel_id) parcel_id, situs_address, situs_city, situs_zip
    FROM staging.stg_foreclosures
    WHERE run_id = :run_id AND situs_address IS NOT NULL
    ORDER BY parcel_id, recording_date DESC, source_record_id DESC
),
fc_geom AS (
    SELECT DISTINCT ON (parcel_id) parcel_id, geom
    FROM staging.stg_foreclosures
    WHERE run_id = :run_id AND geom IS NOT NULL
    ORDER BY parcel_id, recording_date DESC, source_record_id DESC
),
ts_geom AS (
    SELECT DISTINCT ON (parcel_id) parcel_id, geom
    FROM staging.stg_tax_sales
    WHERE run_id = :run_id AND geom IS NOT NULL
    ORDER BY parcel_id, source_record_id DESC
)
SELECT ids.parcel_id,
       CASE WHEN p.situs_address IS NOT NULL THEN p.situs_address ELSE fa.situs_address END AS situs_address,
       CASE WHEN p.situs_address IS NOT NULL THEN p.situs_city    ELSE fa.situs_city    END AS situs_city,
       CASE WHEN p.situs_address IS NOT NULL THEN p.situs_zip     ELSE fa.situs_zip     END AS situs_zip,
       CASE WHEN p.situs_address  IS NOT NULL THEN 'parcels'
            WHEN fa.situs_address IS NOT NULL THEN 'foreclosures' END                     AS address_source,
       p.zoning_code, p.year_built, p.living_area_sqft, p.lot_acres,
       p.land_mkt, p.bldg_mkt, p.total_mkt, p.taxable, p.taxes,
       coalesce(p.geom, fg.geom, tg.geom)                                                AS geom,
       CASE WHEN p.geom  IS NOT NULL THEN 'parcels'
            WHEN fg.geom IS NOT NULL THEN 'foreclosures'
            WHEN tg.geom IS NOT NULL THEN 'tax_sales' END                                AS geom_source
FROM ids
LEFT JOIN staging.stg_parcels p ON p.run_id = :run_id AND p.parcel_id = ids.parcel_id
LEFT JOIN fc_addr fa ON fa.parcel_id = ids.parcel_id
LEFT JOIN fc_geom fg ON fg.parcel_id = ids.parcel_id
LEFT JOIN ts_geom tg ON tg.parcel_id = ids.parcel_id;

-- 2. Upsert across runs. A value is replaced only by a source of equal or higher rank, and a
--    single-source attribute is never replaced by NULL (guarantee 2 in TARGET_ARCHITECTURE §7).
INSERT INTO curated.dim_parcel AS d
    (parcel_id, situs_address, situs_city, situs_zip, address_source, zoning_code, year_built,
     living_area_sqft, lot_acres, land_mkt, bldg_mkt, total_mkt, taxable, taxes, geom, geom_source,
     first_seen_as_of, last_seen_as_of)
SELECT parcel_id, situs_address, situs_city, situs_zip, address_source, zoning_code, year_built,
       living_area_sqft, lot_acres, land_mkt, bldg_mkt, total_mkt, taxable, taxes, geom, geom_source,
       CAST(:as_of AS date), CAST(:as_of AS date)
FROM _parcel
ON CONFLICT (parcel_id) DO UPDATE SET
    situs_address = CASE WHEN curated.source_rank(excluded.address_source) >= curated.source_rank(d.address_source)
                              AND excluded.address_source IS NOT NULL
                         THEN excluded.situs_address ELSE d.situs_address END,
    situs_city    = CASE WHEN curated.source_rank(excluded.address_source) >= curated.source_rank(d.address_source)
                              AND excluded.address_source IS NOT NULL
                         THEN coalesce(excluded.situs_city, d.situs_city) ELSE d.situs_city END,
    situs_zip     = CASE WHEN curated.source_rank(excluded.address_source) >= curated.source_rank(d.address_source)
                              AND excluded.address_source IS NOT NULL
                         THEN coalesce(excluded.situs_zip, d.situs_zip) ELSE d.situs_zip END,
    address_source = CASE WHEN curated.source_rank(excluded.address_source) >= curated.source_rank(d.address_source)
                               AND excluded.address_source IS NOT NULL
                          THEN excluded.address_source ELSE d.address_source END,
    zoning_code      = coalesce(excluded.zoning_code, d.zoning_code),
    year_built       = coalesce(excluded.year_built, d.year_built),
    living_area_sqft = coalesce(excluded.living_area_sqft, d.living_area_sqft),
    lot_acres        = coalesce(excluded.lot_acres, d.lot_acres),
    land_mkt         = coalesce(excluded.land_mkt, d.land_mkt),
    bldg_mkt         = coalesce(excluded.bldg_mkt, d.bldg_mkt),
    total_mkt        = coalesce(excluded.total_mkt, d.total_mkt),
    taxable          = coalesce(excluded.taxable, d.taxable),
    taxes            = coalesce(excluded.taxes, d.taxes),
    geom        = CASE WHEN curated.source_rank(excluded.geom_source) >= curated.source_rank(d.geom_source)
                            AND excluded.geom_source IS NOT NULL
                       THEN excluded.geom ELSE d.geom END,
    geom_source = CASE WHEN curated.source_rank(excluded.geom_source) >= curated.source_rank(d.geom_source)
                            AND excluded.geom_source IS NOT NULL
                       THEN excluded.geom_source ELSE d.geom_source END,
    last_seen_as_of = greatest(d.last_seen_as_of, excluded.last_seen_as_of);

-- 3. Distress events: snapshot diff. Seen events are upserted; events absent from this
--    run's snapshot stay in the table with is_current = false (history is kept).
INSERT INTO curated.fct_distress_event AS e
    (source, source_event_id, event_type, parcel_id, event_date, status, scheduled_date, amount,
     first_seen_as_of, last_seen_as_of, is_current)
SELECT 'tax_sales', source_record_id, 'tax_deed_application', parcel_id, NULL, deed_status, sale_date,
       NULL, CAST(:as_of AS date), CAST(:as_of AS date), true
FROM staging.stg_tax_sales WHERE run_id = :run_id
UNION ALL
SELECT 'foreclosures', source_record_id,
       CASE record_type WHEN 'Lis Pendens'           THEN 'lis_pendens'
                        WHEN 'Notice of Foreclosure' THEN 'notice_of_foreclosure'
                        ELSE 'foreclosure_other' END,
       parcel_id, recording_date, record_type, auction_date, default_amount,
       CAST(:as_of AS date), CAST(:as_of AS date), true
FROM staging.stg_foreclosures WHERE run_id = :run_id
ON CONFLICT (source, source_event_id) DO UPDATE SET
    event_type      = excluded.event_type,
    parcel_id       = excluded.parcel_id,
    event_date      = excluded.event_date,
    status          = excluded.status,
    scheduled_date  = excluded.scheduled_date,
    amount          = excluded.amount,
    last_seen_as_of = excluded.last_seen_as_of,
    is_current      = true;

UPDATE curated.fct_distress_event
SET is_current = false
WHERE is_current AND last_seen_as_of < CAST(:as_of AS date);

-- 4. Code violations: same snapshot-diff semantics.
INSERT INTO curated.code_violation AS v
    (case_id, case_type, case_status, is_open, opened_date, geom, first_seen_as_of, last_seen_as_of, is_current)
SELECT source_record_id, case_type, case_status, is_open, opened_date, geom,
       CAST(:as_of AS date), CAST(:as_of AS date), true
FROM staging.stg_code_violations WHERE run_id = :run_id
ON CONFLICT (case_id) DO UPDATE SET
    case_type       = excluded.case_type,
    case_status     = excluded.case_status,
    is_open         = excluded.is_open,
    opened_date     = excluded.opened_date,
    geom            = excluded.geom,
    last_seen_as_of = excluded.last_seen_as_of,
    is_current      = true;

UPDATE curated.code_violation
SET is_current = false
WHERE is_current AND last_seen_as_of < CAST(:as_of AS date);

INSERT INTO ops.publications (run_id, as_of_date) VALUES (:run_id, :as_of)
ON CONFLICT (run_id) DO NOTHING;
