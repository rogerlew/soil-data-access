BEGIN;
CREATE TABLE soil.survey_unit (
    payload json NOT NULL,
    mukey bigint GENERATED ALWAYS AS ((payload->'mapunit'->0->>'mukey')::bigint) STORED PRIMARY KEY
);
CREATE TABLE soil.survey_snapshot (source_sha256 text PRIMARY KEY);
GRANT SELECT ON soil.survey_unit, soil.survey_snapshot TO soil_serve;
COMMIT;
