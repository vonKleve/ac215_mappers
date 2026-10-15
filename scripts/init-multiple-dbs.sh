#!/bin/bash
set -e
# the above tells the system to open & execute this in bash
# and to exit on error

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
    CREATE USER hapi_admin WITH PASSWORD 'hapi_admin_secret';
    CREATE USER hapi_svc WITH PASSWORD 'hapi_svc_secret';

    CREATE USER ehr_admin WITH PASSWORD 'ehr_admin_secret';
    CREATE USER ehr_svc WITH PASSWORD 'ehr_svc_secret';

    CREATE DATABASE hapi_db OWNER hapi_admin;
    CREATE DATABASE ehr_db OWNER ehr_admin;

    -- Configure HAPI database
    \c hapi_db
    GRANT ALL ON SCHEMA public TO hapi_admin;
    GRANT ALL ON SCHEMA public TO hapi_svc;

    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO hapi_svc;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO hapi_svc;
    
    -- Configure ehr database
    \c ehr_db;
    -- Enable pgvector
    CREATE EXTENSION IF NOT EXISTS vector;

    GRANT ALL ON SCHEMA public TO ehr_admin;
    GRANT ALL ON SCHEMA public TO ehr_svc;

    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO ehr_svc;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO ehr_svc;

    CREATE TABLE IF NOT EXISTS documents (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        title TEXT,
        content TEXT NOT NULL,
        embedding VECTOR(768),
        created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
    );
EOSQL
