-- Stage City of Orlando code enforcement cases for one run.
-- Source payload: Socrata row (all values are strings). gpsx/gpsy are Florida State Plane
-- East, US survey feet (EPSG:2881); PostGIS reprojects to WGS84.
DELETE FROM staging.stg_code_violations WHERE run_id = :run_id;

DELETE FROM ops.quarantine WHERE run_id = :run_id AND source = 'code_violations';

CREATE TEMP TABLE _parsed ON COMMIT DROP AS
SELECT m.source_record_id,
       m.raw_record_id,
       nullif(btrim(p ->> 'casetype'), '')                       AS case_type,
       nullif(btrim(p ->> 'caseinfostatus'), '')                 AS case_status,
       staging.try_date(left(p ->> 'casedt', 10), 'YYYY-MM-DD')  AS opened_date,
       nullif(upper(btrim(p ->> 'derived_address')), '')         AS address,
       staging.try_numeric(p ->> 'gpsx')                         AS x_ft,
       staging.try_numeric(p ->> 'gpsy')                         AS y_ft
FROM raw.extract_manifest m
JOIN raw.source_records r USING (raw_record_id)
CROSS JOIN LATERAL (SELECT r.payload AS p) payload
WHERE m.run_id = :run_id AND m.source = 'code_violations';

CREATE TEMP TABLE _ruled ON COMMIT DROP AS
SELECT *,
       CASE
           WHEN source_record_id LIKE 'nokey:%'                  THEN 'missing_record_id'
           WHEN opened_date IS NULL                              THEN 'unparseable_case_date'
           WHEN x_ft IS NULL OR y_ft IS NULL OR x_ft = 0 OR y_ft = 0 THEN 'missing_coordinates'
           WHEN NOT staging.in_county(geom)                      THEN 'geometry_outside_county'
       END AS rule
FROM (
    SELECT *,
           CASE WHEN x_ft IS NOT NULL AND y_ft IS NOT NULL
                THEN ST_Transform(ST_SetSRID(ST_MakePoint(x_ft, y_ft), 2881), 4326)
           END AS geom
    FROM _parsed
) g;

INSERT INTO staging.stg_code_violations
    (run_id, source_record_id, raw_record_id, case_type, case_status, is_open, opened_date, address, geom)
SELECT :run_id, source_record_id, raw_record_id, case_type, case_status,
       -- Assumption (documented in docs/adr/0005): any status other than these is an open case.
       upper(coalesce(case_status, '')) NOT IN ('CLOSED', 'COMPLIED', 'VOID', 'CANCELLED', 'DISMISSED'),
       opened_date, address, geom
FROM _ruled WHERE rule IS NULL;

INSERT INTO ops.quarantine (run_id, source, source_record_id, raw_record_id, rule)
SELECT :run_id, 'code_violations', source_record_id, raw_record_id, rule
FROM _ruled WHERE rule IS NOT NULL;

DROP TABLE _ruled;

DROP TABLE _parsed;
