-- Schema for ehr_db: the tables that must exist before the application starts.
--
-- Applied automatically on the first start of the Postgres container (from
-- init-multiple-dbs.sh, connected to ehr_db). Every statement must stay
-- idempotent (IF NOT EXISTS) so it is safe to run against an existing database.
--
-- The retrieval tables `chunks` and `chunk_datasets` are not defined here:
-- the ingestion store creates them (PgVectorStore.ensure_schema in
-- adapters/store/chunk_store.py), because the vector size depends on the
-- embedding model.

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
