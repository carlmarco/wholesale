-- Stage tax sale (tax deed application) records for one run.
-- Source payload: GeoJSON feature; fields under "properties", point under "geometry".
DELETE FROM staging.stg_tax_sales WHERE run_id = :run_id;

DELETE FROM ops.quarantine WHERE run_id = :run_id AND source = 'tax_sales';

CREATE TEMP TABLE _parsed ON COMMIT DROP AS
SELECT m.source_record_id,
       m.raw_record_id,
       nullif(btrim(r.payload #>> '{properties,USER_TDA_NUM}'), '')            AS tda_number,
       staging.normalize_parcel_id(r.payload #>> '{properties,USER_PARCEL}')   AS parcel_id,
       nullif(btrim(r.payload #>> '{properties,USER_Sale_Date}'), '')          AS sale_date_raw,
       coalesce(staging.try_date(r.payload #>> '{properties,USER_Sale_Date}', 'MM/DD/YYYY'),
                staging.epoch_ms_to_date(r.payload #> '{properties,USER_Sale_Date}')) AS sale_date,
       nullif(btrim(r.payload #>> '{properties,USER_Deed_Status}'), '')        AS deed_status,
       CASE WHEN jsonb_typeof(r.payload #> '{geometry,coordinates,0}') = 'number'
             AND jsonb_typeof(r.payload #> '{geometry,coordinates,1}') = 'number'
            THEN ST_SetSRID(ST_MakePoint((r.payload #>> '{geometry,coordinates,0}')::float8,
                                         (r.payload #>> '{geometry,coordinates,1}')::float8), 4326)
       END AS geom
FROM raw.extract_manifest m
JOIN raw.source_records r USING (raw_record_id)
WHERE m.run_id = :run_id AND m.source = 'tax_sales';

CREATE TEMP TABLE _ruled ON COMMIT DROP AS
SELECT *,
       CASE
           WHEN source_record_id LIKE 'nokey:%'                 THEN 'missing_record_id'
           WHEN parcel_id IS NULL                               THEN 'invalid_parcel_id'
           WHEN deed_status IS NULL                             THEN 'missing_deed_status'
           WHEN sale_date_raw IS NOT NULL AND sale_date IS NULL THEN 'unparseable_sale_date'
           WHEN geom IS NOT NULL AND NOT staging.in_county(geom) THEN 'geometry_outside_county'
       END AS rule
FROM _parsed;

INSERT INTO staging.stg_tax_sales
    (run_id, source_record_id, raw_record_id, tda_number, parcel_id, sale_date, deed_status, geom)
SELECT :run_id, source_record_id, raw_record_id, tda_number, parcel_id, sale_date, deed_status, geom
FROM _ruled WHERE rule IS NULL;

INSERT INTO ops.quarantine (run_id, source, source_record_id, raw_record_id, rule)
SELECT :run_id, 'tax_sales', source_record_id, raw_record_id, rule
FROM _ruled WHERE rule IS NOT NULL;

DROP TABLE _ruled;

DROP TABLE _parsed;
