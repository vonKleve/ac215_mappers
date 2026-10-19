-- Schema for ehr_db: the single source of truth for every application table.
--
-- Applied automatically on the first start of the Postgres container (from
-- init-multiple-dbs.sh, connected to ehr_db), and re-applied by
-- demo/seed_rag_demo.py. Every statement must stay idempotent (IF NOT EXISTS)
-- so it is safe to run against an existing database.

CREATE EXTENSION IF NOT EXISTS vector;

-- Conversational agent: vector search over general documents
-- (domains/map_agent, Gemini gemini-embedding-001 embeddings)
CREATE TABLE IF NOT EXISTS documents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title TEXT,
    content TEXT NOT NULL,
    embedding VECTOR(768),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Patient-scoped RAG retrieval contract (domains/retrieval)
CREATE TABLE IF NOT EXISTS rag_index_metadata (
    dataset_id TEXT NOT NULL,
    index_version TEXT NOT NULL,
    model_id TEXT NOT NULL,
    model_revision TEXT NOT NULL,
    dimension INTEGER NOT NULL CHECK (dimension > 0),
    normalization TEXT NOT NULL,
    metric TEXT NOT NULL,
    chunking_version TEXT NOT NULL,
    PRIMARY KEY (dataset_id, index_version)
);

CREATE TABLE IF NOT EXISTS rag_chunks (
    chunk_id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL,
    content TEXT NOT NULL,
    embedding VECTOR(128) NOT NULL,
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    event_time TIMESTAMPTZ,
    source_reference TEXT NOT NULL,
    source_uri TEXT,
    dataset_id TEXT NOT NULL,
    index_version TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    FOREIGN KEY (dataset_id, index_version)
        REFERENCES rag_index_metadata (dataset_id, index_version)
);

CREATE INDEX IF NOT EXISTS rag_chunks_patient_dataset_idx
    ON rag_chunks (patient_id, dataset_id, index_version);

-- Patient record chunks for retrieval: filled by `python -m ingestion`, read through
-- PgVectorStore (domains/retrieval/store/chunk_store.py). One row per chunk: a FHIR
-- record (or one lab/vital history) as readable text, its embedding, and the FHIR IDs
-- it was built from (source_ids, used for citations). VECTOR(384) matches the
-- embedding model (EMBEDDING_MODEL, all-MiniLM-L6-v2); ingestion checks it.
-- Search is exact and always scoped to one patient, so there is no vector index.
CREATE TABLE IF NOT EXISTS chunks (
    id            TEXT PRIMARY KEY,
    patient_id    TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    date          DATE,
    text          TEXT NOT NULL,
    source_ids    TEXT[] NOT NULL,
    dataset       TEXT NOT NULL,
    embedding     VECTOR(384) NOT NULL
);

CREATE INDEX IF NOT EXISTS chunks_patient_idx ON chunks (patient_id);
CREATE INDEX IF NOT EXISTS chunks_dataset_idx ON chunks (dataset);

-- One row per indexed dataset: embedding model, chunk count, when it was indexed.
CREATE TABLE IF NOT EXISTS chunk_datasets (
    dataset         TEXT PRIMARY KEY,
    embedding_model TEXT NOT NULL,
    chunk_count     INTEGER NOT NULL,
    indexed_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
