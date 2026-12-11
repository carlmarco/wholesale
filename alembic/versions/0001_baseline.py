"""Baseline: raw, staging, curated and ops schemas.

Replaces the four historical migrations, which never matched the ORM models (see
audit/FINDINGS.md DE-001). Written as plain SQL so the schema is readable in review.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-11
"""

from alembic import op

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None

# Orange County, FL with a small margin (lon/lat, EPSG:4326).
BBOX = "ST_MakeEnvelope(-81.70, 28.30, -80.85, 28.80, 4326)"

UPGRADE = f"""
CREATE EXTENSION IF NOT EXISTS postgis;

CREATE SCHEMA ops;
CREATE SCHEMA raw;
CREATE SCHEMA staging;
CREATE SCHEMA curated;

-- ------------------------------------------------------------------ ops
CREATE TABLE ops.pipeline_runs (
    run_id       uuid PRIMARY KEY,
    as_of_date   date NOT NULL,
    mode         text NOT NULL CHECK (mode IN ('fixtures', 'live')),
    status       text NOT NULL CHECK (status IN ('running', 'succeeded', 'failed')),
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    error        text
);
CREATE INDEX pipeline_runs_as_of_idx ON ops.pipeline_runs (as_of_date);

CREATE TABLE ops.pipeline_run_steps (
    run_id         uuid NOT NULL REFERENCES ops.pipeline_runs ON DELETE CASCADE,
    step           text NOT NULL,
    attempt        integer NOT NULL DEFAULT 1,
    status         text NOT NULL CHECK (status IN ('running', 'succeeded', 'failed')),
    started_at     timestamptz NOT NULL DEFAULT now(),
    finished_at    timestamptz,
    rows_in        bigint,
    rows_out       bigint,
    rows_rejected  bigint,
    metrics        jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    error          text,
    PRIMARY KEY (run_id, step)
);

-- One row per run and source: what the extractor saw.
CREATE TABLE ops.source_extracts (
    run_id            uuid NOT NULL REFERENCES ops.pipeline_runs ON DELETE CASCADE,
    source            text NOT NULL,
    fetched           integer NOT NULL CHECK (fetched >= 0),
    distinct_records  integer NOT NULL CHECK (distinct_records >= 0),
    duplicates        integer NOT NULL CHECK (duplicates >= 0),
    new_payloads      integer NOT NULL CHECK (new_payloads >= 0),
    finished_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, source),
    CHECK (fetched = distinct_records + duplicates)
);

CREATE TABLE ops.dq_results (
    run_id      uuid NOT NULL REFERENCES ops.pipeline_runs ON DELETE CASCADE,
    check_name  text NOT NULL,
    source      text NOT NULL DEFAULT '*',
    status      text NOT NULL CHECK (status IN ('pass', 'warn', 'fail')),
    observed    numeric,
    threshold   numeric,
    detail      text,
    checked_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, check_name, source)
);

CREATE TABLE ops.publications (
    run_id        uuid PRIMARY KEY REFERENCES ops.pipeline_runs,
    as_of_date    date NOT NULL,
    published_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX publications_as_of_idx ON ops.publications (as_of_date);

-- ------------------------------------------------------------------ raw
-- Append-only. A payload is stored once per distinct content; the manifest records
-- which payloads each run observed.
CREATE TABLE raw.source_records (
    raw_record_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source            text NOT NULL,
    source_record_id  text NOT NULL,
    payload           jsonb NOT NULL,
    payload_sha256    text NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{{64}}$'),
    first_run_id      uuid NOT NULL REFERENCES ops.pipeline_runs,
    first_fetched_at  timestamptz NOT NULL,
    UNIQUE (source, source_record_id, payload_sha256)
);

CREATE TABLE raw.extract_manifest (
    run_id            uuid NOT NULL REFERENCES ops.pipeline_runs ON DELETE CASCADE,
    source            text NOT NULL,
    source_record_id  text NOT NULL,
    raw_record_id     bigint NOT NULL REFERENCES raw.source_records,
    fetched_at        timestamptz NOT NULL,
    PRIMARY KEY (run_id, source, source_record_id)
);

CREATE TABLE ops.quarantine (
    run_id            uuid NOT NULL REFERENCES ops.pipeline_runs ON DELETE CASCADE,
    source            text NOT NULL,
    source_record_id  text NOT NULL,
    raw_record_id     bigint NOT NULL REFERENCES raw.source_records,
    rule              text NOT NULL,
    PRIMARY KEY (run_id, source, source_record_id)
);
CREATE INDEX quarantine_rule_idx ON ops.quarantine (source, rule);

-- ------------------------------------------------------------------ staging helpers
-- Casts that return NULL instead of raising, so one bad value cannot abort a batch.
CREATE FUNCTION staging.try_numeric(v text) RETURNS numeric
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN v ~ '^\\s*-?[0-9]+(\\.[0-9]+)?\\s*$' THEN v::numeric END
$$;

CREATE FUNCTION staging.try_date(v text, fmt text) RETURNS date
LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE d date;
BEGIN
    IF v IS NULL OR btrim(v) = '' THEN RETURN NULL; END IF;
    d := to_date(btrim(v), fmt);
    -- to_date is lenient (e.g. month 13 rolls over); reject anything that does not round-trip.
    IF to_char(d, fmt) <> btrim(v) THEN RETURN NULL; END IF;
    RETURN d;
EXCEPTION WHEN others THEN
    RETURN NULL;
END
$$;

-- ArcGIS date fields are epoch milliseconds (UTC instant of the stored date).
CREATE FUNCTION staging.epoch_ms_to_date(v jsonb) RETURNS date
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN jsonb_typeof(v) = 'number'
                THEN (to_timestamp((v::text)::numeric / 1000) AT TIME ZONE 'UTC')::date END
$$;

-- Mirrors wholesaler.parcel_id.normalize_parcel_id (parity is tested).
CREATE FUNCTION staging.normalize_parcel_id(v text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
    WITH t AS (
        SELECT regexp_match(btrim(v), '^([0-9]{{2}})-([0-9]{{2}})-([0-9]{{2}})-([0-9]{{4}})-([0-9]{{2}})-([0-9]{{3}})$') AS m,
               replace(btrim(v), ' ', '') AS c
    )
    SELECT CASE
        WHEN m IS NOT NULL THEN
            CASE WHEN m[1]::int BETWEEN 1 AND 36 AND m[2]::int BETWEEN 20 AND 24 AND m[3]::int BETWEEN 27 AND 34
                 THEN m[3] || m[2] || m[1] || m[4] || m[5] || m[6] END
        WHEN c ~ '^[0-9]{{15}}$'
             AND substr(c, 5, 2)::int BETWEEN 1 AND 36
             AND substr(c, 3, 2)::int BETWEEN 20 AND 24
             AND substr(c, 1, 2)::int BETWEEN 27 AND 34
            THEN c
    END
    FROM t
$$;

CREATE FUNCTION staging.in_county(g geometry) RETURNS boolean
LANGUAGE sql IMMUTABLE AS $$
    SELECT g IS NOT NULL AND ST_IsValid(g) AND ST_SRID(g) = 4326 AND ST_Within(g, {BBOX})
$$;

-- ------------------------------------------------------------------ staging
CREATE TABLE staging.stg_tax_sales (
    run_id            uuid NOT NULL REFERENCES ops.pipeline_runs ON DELETE CASCADE,
    source_record_id  text NOT NULL,
    raw_record_id     bigint NOT NULL REFERENCES raw.source_records,
    tda_number        text NOT NULL,
    parcel_id         text NOT NULL CHECK (parcel_id ~ '^[0-9]{{15}}$'),
    sale_date         date,
    deed_status       text NOT NULL,
    geom              geometry(Point, 4326),
    PRIMARY KEY (run_id, source_record_id)
);

CREATE TABLE staging.stg_foreclosures (
    run_id            uuid NOT NULL REFERENCES ops.pipeline_runs ON DELETE CASCADE,
    source_record_id  text NOT NULL,
    raw_record_id     bigint NOT NULL REFERENCES raw.source_records,
    parcel_id         text NOT NULL CHECK (parcel_id ~ '^[0-9]{{15}}$'),
    record_type       text NOT NULL,
    property_type     text,
    situs_address     text,
    situs_city        text,
    situs_zip         text,
    recording_date    date NOT NULL,
    entered_date      date,
    auction_date      date,
    default_amount    numeric(14, 2),
    opening_bid       numeric(14, 2),
    lender_name       text,
    geom              geometry(Point, 4326),
    PRIMARY KEY (run_id, source_record_id)
);

CREATE TABLE staging.stg_parcels (
    run_id            uuid NOT NULL REFERENCES ops.pipeline_runs ON DELETE CASCADE,
    source_record_id  text NOT NULL,
    raw_record_id     bigint NOT NULL REFERENCES raw.source_records,
    parcel_id         text NOT NULL CHECK (parcel_id ~ '^[0-9]{{15}}$'),
    situs_address     text,
    situs_city        text,
    situs_zip         text,
    zoning_code       text,
    year_built        integer,
    living_area_sqft  numeric(12, 2),
    lot_acres         numeric(12, 4),
    land_mkt          numeric(14, 2),
    bldg_mkt          numeric(14, 2),
    total_mkt         numeric(14, 2),
    taxable           numeric(14, 2),
    taxes             numeric(14, 2),
    geom              geometry(Point, 4326),
    PRIMARY KEY (run_id, source_record_id),
    UNIQUE (run_id, parcel_id)
);

CREATE TABLE staging.stg_code_violations (
    run_id            uuid NOT NULL REFERENCES ops.pipeline_runs ON DELETE CASCADE,
    source_record_id  text NOT NULL,
    raw_record_id     bigint NOT NULL REFERENCES raw.source_records,
    case_type         text,
    case_status       text,
    is_open           boolean NOT NULL,
    opened_date       date NOT NULL,
    address           text,
    geom              geometry(Point, 4326) NOT NULL,
    PRIMARY KEY (run_id, source_record_id)
);

-- ------------------------------------------------------------------ curated
-- Survivorship priority for attributes several sources can supply (higher wins).
CREATE FUNCTION curated.source_rank(source text) RETURNS integer
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE source WHEN 'parcels' THEN 3 WHEN 'foreclosures' THEN 2 WHEN 'tax_sales' THEN 1 ELSE 0 END
$$;

CREATE TABLE curated.dim_parcel (
    parcel_id          text PRIMARY KEY CHECK (parcel_id ~ '^[0-9]{{15}}$'),
    situs_address      text,
    situs_city         text,
    situs_zip          text,
    zoning_code        text,
    year_built         integer,
    living_area_sqft   numeric(12, 2),
    lot_acres          numeric(12, 4),
    land_mkt           numeric(14, 2),
    bldg_mkt           numeric(14, 2),
    total_mkt          numeric(14, 2),
    taxable            numeric(14, 2),
    taxes              numeric(14, 2),
    geom               geometry(Point, 4326) CHECK (geom IS NULL OR staging.in_county(geom)),
    geom_source        text CHECK (geom_source IN ('parcels', 'foreclosures', 'tax_sales')),
    address_source     text CHECK (address_source IN ('parcels', 'foreclosures')),
    first_seen_as_of   date NOT NULL,
    last_seen_as_of    date NOT NULL,
    CHECK ((geom IS NULL) = (geom_source IS NULL))
);
CREATE INDEX dim_parcel_geog_gist ON curated.dim_parcel USING gist ((geom::geography));

CREATE TABLE curated.fct_distress_event (
    source            text NOT NULL CHECK (source IN ('tax_sales', 'foreclosures')),
    source_event_id   text NOT NULL,
    event_type        text NOT NULL CHECK (event_type IN
                        ('tax_deed_application', 'lis_pendens', 'notice_of_foreclosure', 'foreclosure_other')),
    parcel_id         text NOT NULL REFERENCES curated.dim_parcel,
    event_date        date,
    status            text,
    scheduled_date    date,
    amount            numeric(14, 2),
    first_seen_as_of  date NOT NULL,
    last_seen_as_of   date NOT NULL,
    is_current        boolean NOT NULL,
    PRIMARY KEY (source, source_event_id),
    CHECK (first_seen_as_of <= last_seen_as_of)
);
CREATE INDEX fct_distress_event_parcel_idx ON curated.fct_distress_event (parcel_id) WHERE is_current;

CREATE TABLE curated.code_violation (
    case_id           text PRIMARY KEY,
    case_type         text,
    case_status       text,
    is_open           boolean NOT NULL,
    opened_date       date NOT NULL,
    geom              geometry(Point, 4326) NOT NULL CHECK (staging.in_county(geom)),
    first_seen_as_of  date NOT NULL,
    last_seen_as_of   date NOT NULL,
    is_current        boolean NOT NULL
);
CREATE INDEX code_violation_geog_gist ON curated.code_violation USING gist ((geom::geography));

CREATE TABLE curated.parcel_violation_proximity (
    parcel_id            text NOT NULL REFERENCES curated.dim_parcel,
    as_of_date           date NOT NULL,
    radius_m             numeric(10, 3) NOT NULL,
    n_violations         integer NOT NULL,
    n_open_violations    integer NOT NULL,
    nearest_case_id      text,
    nearest_violation_m  numeric(10, 1),
    PRIMARY KEY (parcel_id, as_of_date),
    CHECK (n_open_violations <= n_violations)
);

CREATE TABLE curated.lead_score_daily (
    parcel_id   text NOT NULL REFERENCES curated.dim_parcel,
    as_of_date  date NOT NULL,
    score       smallint NOT NULL CHECK (score BETWEEN 0 AND 100),
    tier        char(1) NOT NULL CHECK (tier IN ('A', 'B', 'C', 'D')),
    components  jsonb NOT NULL,
    PRIMARY KEY (parcel_id, as_of_date)
);
CREATE INDEX lead_score_daily_as_of_tier_idx ON curated.lead_score_daily (as_of_date, tier, score DESC);

-- ------------------------------------------------------------------ views
CREATE VIEW ops.v_reconciliation AS
SELECT e.run_id,
       e.source,
       e.fetched,
       e.duplicates,
       e.distinct_records,
       coalesce(s.staged, 0)       AS staged,
       coalesce(q.quarantined, 0)  AS quarantined,
       e.fetched = coalesce(s.staged, 0) + coalesce(q.quarantined, 0) + e.duplicates AS balanced
FROM ops.source_extracts e
LEFT JOIN LATERAL (
    SELECT count(*) AS staged FROM (
        SELECT run_id FROM staging.stg_tax_sales       WHERE e.source = 'tax_sales'       AND run_id = e.run_id
        UNION ALL
        SELECT run_id FROM staging.stg_foreclosures    WHERE e.source = 'foreclosures'    AND run_id = e.run_id
        UNION ALL
        SELECT run_id FROM staging.stg_parcels         WHERE e.source = 'parcels'         AND run_id = e.run_id
        UNION ALL
        SELECT run_id FROM staging.stg_code_violations WHERE e.source = 'code_violations' AND run_id = e.run_id
    ) x
) s ON true
LEFT JOIN LATERAL (
    SELECT count(*) AS quarantined FROM ops.quarantine q
    WHERE q.run_id = e.run_id AND q.source = e.source
) q ON true;

CREATE VIEW ops.v_source_freshness AS
SELECT e.source,
       max(r.as_of_date)   AS last_as_of_date,
       max(e.finished_at)  AS last_extracted_at
FROM ops.source_extracts e
JOIN ops.pipeline_runs r USING (run_id)
WHERE r.status = 'succeeded'
GROUP BY e.source;

CREATE VIEW curated.v_current_leads AS
SELECT l.as_of_date, l.parcel_id, l.score, l.tier, l.components,
       p.situs_address, p.situs_city, p.situs_zip, p.total_mkt,
       ST_Y(p.geom) AS latitude, ST_X(p.geom) AS longitude
FROM curated.lead_score_daily l
JOIN curated.dim_parcel p USING (parcel_id)
WHERE l.as_of_date = (SELECT max(as_of_date) FROM curated.lead_score_daily);
"""

DOWNGRADE = """
DROP SCHEMA curated CASCADE;
DROP SCHEMA staging CASCADE;
DROP SCHEMA raw CASCADE;
DROP SCHEMA ops CASCADE;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
