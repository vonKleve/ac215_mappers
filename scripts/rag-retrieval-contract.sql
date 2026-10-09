CREATE EXTENSION IF NOT EXISTS vector;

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
