-- Stage property appraiser parcel attributes for one run.
-- Source payload: ArcGIS JSON feature (geometry not requested; point from LATITUDE/LONGITUDE).
-- AYB = 0 and blank numeric fields mean "unknown" at the source and become NULL.
DELETE FROM staging.stg_parcels WHERE run_id = :run_id;

DELETE FROM ops.quarantine WHERE run_id = :run_id AND source = 'parcels';

CREATE TEMP TABLE _parsed ON COMMIT DROP AS
SELECT m.source_record_id,
       m.raw_record_id,
       staging.normalize_parcel_id(a ->> 'PARCEL')                     AS parcel_id,
       nullif(upper(btrim(a ->> 'SITUS')), '')                         AS situs_address,
       nullif(upper(btrim(a ->> 'SITUS_CITY')), '')                    AS situs_city,
       nullif(btrim(a ->> 'SITUS_ZIP'), '')                            AS situs_zip,
       nullif(btrim(a ->> 'ZONING_CODE'), '')                          AS zoning_code,
       nullif(staging.try_numeric(a ->> 'AYB'), 0)::integer            AS year_built,
       staging.try_numeric(a ->> 'LIVING_AREA')                        AS living_area_sqft,
       staging.try_numeric(a ->> 'ACREAGE')                            AS lot_acres,
       staging.try_numeric(a ->> 'LAND_MKT')                           AS land_mkt,
       staging.try_numeric(a ->> 'BLDG_MKT')                           AS bldg_mkt,
       staging.try_numeric(a ->> 'TOTAL_MKT')                          AS total_mkt,
       staging.try_numeric(a ->> 'TAXABLE')                            AS taxable,
       staging.try_numeric(a ->> 'TAXES')                              AS taxes,
       CASE WHEN jsonb_typeof(a -> 'LONGITUDE') = 'number' AND jsonb_typeof(a -> 'LATITUDE') = 'number'
            THEN ST_SetSRID(ST_MakePoint((a ->> 'LONGITUDE')::float8, (a ->> 'LATITUDE')::float8), 4326)
       END AS geom
FROM raw.extract_manifest m
JOIN raw.source_records r USING (raw_record_id)
CROSS JOIN LATERAL (SELECT r.payload -> 'attributes' AS a) attrs
WHERE m.run_id = :run_id AND m.source = 'parcels';

CREATE TEMP TABLE _ruled ON COMMIT DROP AS
SELECT *,
       CASE
           WHEN parcel_id IS NULL                                     THEN 'invalid_parcel_id'
           WHEN row_number() OVER (PARTITION BY parcel_id ORDER BY source_record_id) > 1
                                                                      THEN 'duplicate_parcel_id'
           WHEN least(land_mkt, bldg_mkt, total_mkt, taxable, taxes) < 0 THEN 'negative_value'
           WHEN year_built NOT BETWEEN 1800 AND extract(year FROM CAST(:as_of AS date)) + 1
                                                                      THEN 'implausible_year_built'
           WHEN geom IS NOT NULL AND NOT staging.in_county(geom)      THEN 'geometry_outside_county'
       END AS rule
FROM _parsed;

INSERT INTO staging.stg_parcels
    (run_id, source_record_id, raw_record_id, parcel_id, situs_address, situs_city, situs_zip,
     zoning_code, year_built, living_area_sqft, lot_acres, land_mkt, bldg_mkt, total_mkt, taxable,
     taxes, geom)
SELECT :run_id, source_record_id, raw_record_id, parcel_id, situs_address, situs_city, situs_zip,
       zoning_code, year_built, living_area_sqft, lot_acres, land_mkt, bldg_mkt, total_mkt, taxable,
       taxes, geom
FROM _ruled WHERE rule IS NULL;

INSERT INTO ops.quarantine (run_id, source, source_record_id, raw_record_id, rule)
SELECT :run_id, 'parcels', source_record_id, raw_record_id, rule
FROM _ruled WHERE rule IS NOT NULL;

DROP TABLE _ruled;

DROP TABLE _parsed;
