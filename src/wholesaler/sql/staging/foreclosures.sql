-- Stage foreclosure filings (lis pendens / notice of foreclosure) for one run.
-- Source payload: ArcGIS JSON feature; fields under "attributes", point as geometry.x/y.
-- Dates are epoch milliseconds and are converted in UTC (see staging.epoch_ms_to_date).
DELETE FROM staging.stg_foreclosures WHERE run_id = :run_id;

DELETE FROM ops.quarantine WHERE run_id = :run_id AND source = 'foreclosures';

CREATE TEMP TABLE _parsed ON COMMIT DROP AS
SELECT m.source_record_id,
       m.raw_record_id,
       staging.normalize_parcel_id(a ->> 'PARCEL_NUMBER')                      AS parcel_id,
       nullif(btrim(a ->> 'RECORD_TYPE_DESCRIPTION'), '')                      AS record_type,
       nullif(btrim(a ->> 'PROPERTY_TYPE'), '')                                AS property_type,
       nullif(upper(btrim(a ->> 'SITUS_ADDRESS')), '')                         AS situs_address,
       nullif(upper(btrim(a ->> 'SITUS_CITY')), '')                            AS situs_city,
       nullif(btrim(a ->> 'SITUS_ZIP'), '')                                    AS situs_zip,
       staging.epoch_ms_to_date(a -> 'RECORDING_DATE')                         AS recording_date,
       staging.epoch_ms_to_date(a -> 'ENTERED_DATE')                           AS entered_date,
       staging.epoch_ms_to_date(a -> 'AUCTION_DATE')                           AS auction_date,
       staging.try_numeric(a ->> 'DEFAULT_AMOUNT')                             AS default_amount,
       staging.try_numeric(a ->> 'OPENING_BID')                                AS opening_bid,
       nullif(btrim(a ->> 'LENDER_NAME'), '')                                  AS lender_name,
       CASE WHEN jsonb_typeof(r.payload #> '{geometry,x}') = 'number'
             AND jsonb_typeof(r.payload #> '{geometry,y}') = 'number'
            THEN ST_SetSRID(ST_MakePoint((r.payload #>> '{geometry,x}')::float8,
                                         (r.payload #>> '{geometry,y}')::float8), 4326)
       END AS geom
FROM raw.extract_manifest m
JOIN raw.source_records r USING (raw_record_id)
CROSS JOIN LATERAL (SELECT r.payload -> 'attributes' AS a) attrs
WHERE m.run_id = :run_id AND m.source = 'foreclosures';

CREATE TEMP TABLE _ruled ON COMMIT DROP AS
SELECT *,
       CASE
           WHEN source_record_id LIKE 'nokey:%'                  THEN 'missing_record_id'
           WHEN parcel_id IS NULL                                THEN 'invalid_parcel_id'
           WHEN record_type IS NULL                              THEN 'missing_record_type'
           WHEN recording_date IS NULL                           THEN 'missing_recording_date'
           WHEN default_amount < 0 OR opening_bid < 0            THEN 'negative_amount'
           WHEN geom IS NOT NULL AND NOT staging.in_county(geom) THEN 'geometry_outside_county'
       END AS rule
FROM _parsed;

INSERT INTO staging.stg_foreclosures
    (run_id, source_record_id, raw_record_id, parcel_id, record_type, property_type, situs_address,
     situs_city, situs_zip, recording_date, entered_date, auction_date, default_amount, opening_bid,
     lender_name, geom)
SELECT :run_id, source_record_id, raw_record_id, parcel_id, record_type, property_type, situs_address,
       situs_city, situs_zip, recording_date, entered_date, auction_date, default_amount, opening_bid,
       lender_name, geom
FROM _ruled WHERE rule IS NULL;

INSERT INTO ops.quarantine (run_id, source, source_record_id, raw_record_id, rule)
SELECT :run_id, 'foreclosures', source_record_id, raw_record_id, rule
FROM _ruled WHERE rule IS NOT NULL;

DROP TABLE _ruled;

DROP TABLE _parsed;
