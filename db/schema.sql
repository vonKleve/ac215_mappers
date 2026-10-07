-- MAP database schema. Safe to run repeatedly (everything is IF NOT EXISTS).
-- Applied automatically on a fresh local database (compose.yaml) and by the ingestion job,
-- which also covers Cloud SQL, where Docker's init hook doesn't exist.
-- Design notes: docs/data.md#storage

CREATE EXTENSION IF NOT EXISTS vector;

-- One row per patient. Deleting a patient cascades to all of their data.
CREATE TABLE IF NOT EXISTS patients (
    id              TEXT PRIMARY KEY,               -- FHIR Patient.id
    given_name      TEXT,
    family_name     TEXT,
    birth_date      DATE,
    gender          TEXT,
    deceased_at     TIMESTAMPTZ,
    source          TEXT NOT NULL,                  -- 'synthea', 'mimic', 'upload'
    raw             JSONB NOT NULL                  -- full original FHIR resource
);

-- One row per kept FHIR resource. Its id is what answer claims cite.
CREATE TABLE IF NOT EXISTS fhir_resources (
    id              TEXT PRIMARY KEY,               -- FHIR resource id
    patient_id      TEXT NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    resource_type   TEXT NOT NULL,                  -- 'Observation', 'Condition', ...
    code_system     TEXT,                           -- 'loinc', 'snomed', 'rxnorm', 'cvx'
    code            TEXT,
    display         TEXT,                           -- e.g. 'Hypertension (disorder)'
    category        TEXT,                           -- Observation: 'laboratory', 'vital-signs', ...
    status          TEXT,                           -- Condition: clinical status; others: FHIR status
    effective_at    TIMESTAMPTZ,                    -- the type's main date (see docs/data.md)
    ended_at        TIMESTAMPTZ,                    -- Condition abatement, Encounter/Procedure end
    value_text      TEXT,                           -- coded or text Observation values, e.g. 'Never smoked'
    encounter_id    TEXT,                           -- the visit this record belongs to
    source          TEXT NOT NULL,
    raw             JSONB NOT NULL,
    UNIQUE (id, patient_id)                         -- lets other tables require a matching patient
);
CREATE INDEX IF NOT EXISTS fhir_resources_patient_type_date
    ON fhir_resources (patient_id, resource_type, effective_at);
CREATE INDEX IF NOT EXISTS fhir_resources_patient_code
    ON fhir_resources (patient_id, code);

-- One row per numeric value. Blood pressure contributes two rows (systolic, diastolic)
-- that both point at the same resource_id. The composite foreign key guarantees a measurement's
-- patient_id matches its source record's, so one patient's values can't be filed under another's.
CREATE TABLE IF NOT EXISTS measurements (
    resource_id     TEXT NOT NULL,
    patient_id      TEXT NOT NULL,
    code            TEXT NOT NULL,                  -- LOINC code of this value (component code for BP)
    display         TEXT,
    effective_at    TIMESTAMPTZ NOT NULL,
    value           NUMERIC NOT NULL,               -- exact decimal, so 105.01 stays 105.01
    unit            TEXT,
    PRIMARY KEY (resource_id, code),
    FOREIGN KEY (resource_id, patient_id) REFERENCES fhir_resources (id, patient_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS measurements_patient_code_date
    ON measurements (patient_id, code, effective_at);

-- One row per text chunk for semantic search: either a patient's note (patient_id + source_resource_id)
-- or shared reference material such as MedlinePlus (source_url, patient_id NULL).
-- As with measurements, a note chunk's patient_id must match its source record's.
CREATE TABLE IF NOT EXISTS chunks (
    id                  BIGSERIAL PRIMARY KEY,
    patient_id          TEXT REFERENCES patients(id) ON DELETE CASCADE,
    source_resource_id  TEXT,
    source_url          TEXT,
    chunk_index         INTEGER NOT NULL,
    text                TEXT NOT NULL,
    embedding           vector(768),                -- NULL until the embedding step runs
    embedding_model     TEXT,
    CHECK ((source_resource_id IS NULL) <> (source_url IS NULL)),
    CHECK (source_resource_id IS NULL OR patient_id IS NOT NULL),
    UNIQUE NULLS NOT DISTINCT (source_resource_id, source_url, chunk_index),
    FOREIGN KEY (source_resource_id, patient_id) REFERENCES fhir_resources (id, patient_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS chunks_patient ON chunks (patient_id);
CREATE INDEX IF NOT EXISTS chunks_embedding
    ON chunks USING hnsw (embedding vector_cosine_ops);
