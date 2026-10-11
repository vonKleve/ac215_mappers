# Ingestion

Turns raw FHIR bundles (Synthea / Coherent) into the two stores MAP reads from:

```text
data/raw/coherent/fhir/*.json
   ├── load-hapi ──► HAPI FHIR (hapi_db)          system of record: exact, structured queries
   └── chunk ─────► data/processed/<dataset>/chunks.jsonl
                      └── index ──► pgvector (ehr_db.chunks)   semantic search, one patient at a time
```

Data never goes into git (`data/` is ignored). It is downloaded by script and versioned with DVC.

## Run it

From the repo root, with `docker compose up -d` running:

```bash
docker compose exec rag-app python -m ingestion download-coherent --dry-run   # what would download
docker compose exec rag-app python -m ingestion download-coherent             # ~6.6 GB, safe to re-run
docker compose exec rag-app python -m ingestion all --limit 5                 # quick test: 5 patients
docker compose exec rag-app python -m ingestion all                           # everything
docker compose exec rag-app python -m ingestion stats
docker compose exec rag-app python -m ingestion search --list-patients
docker compose exec rag-app python -m ingestion search --patient "Abe Frami" "How has my cholesterol changed?"
```

`all` = `load-hapi`, then `chunk`, then `index`; each can also run on its own. Every step is safe to
re-run: patients already in HAPI and chunks already embedded are skipped. After changing the
chunker, run `index --reset` so changed chunks are re-embedded.

The first `index` or `search` downloads the embedding model (about 90 MB) into the `model_cache`
Docker volume.

## Design decisions

- **Same IDs everywhere.** Synthea bundles ask the server to assign new IDs (`POST`). The loader
  rewrites each entry to `PUT <Type>/<id>`, so HAPI keeps Synthea's IDs. A chunk's `id` and
  `source_ids` can always be looked up in HAPI, which is what the veracity checker needs.
  Re-running the load updates records instead of duplicating them.
- **Shared bundles first.** `hospitalInformation*` and `practitionerInformation*` are loaded before
  patients, because patient bundles point to them by identifier.
- **Skipped types:** `Claim`, `ExplanationOfBenefit` (billing) and `Provenance` (audit trail) are
  neither loaded nor chunked, so HAPI and the chunks always cover the same records.
- **Datasets are tagged.** Every chunk carries `dataset` (default `coherent-11-07-2022`), and
  `chunk_datasets` records the embedding model and when it was indexed. The Synthea Boston pilot
  will be a second dataset: `--fhir-dir data/raw/<pilot>/fhir --dataset <pilot-name>`.
- **Exact search per patient.** No approximate vector index: each search is limited to one
  patient's rows, so an exact scan is fast, and it never silently returns fewer than k results.
- **Embeddings:** `sentence-transformers/all-MiniLM-L6-v2` via fastembed (ONNX on CPU, no API key),
  384 dimensions. Change with the `EMBEDDING_MODEL` env var, then `index --reset`.

## Code map

| File | What it does |
|---|---|
| `ingestion/coherent_download.py` | Downloads the Coherent subset (FHIR + DICOM + DNA) from the public S3 bucket |
| `ingestion/fhir_loader.py` | Loads bundles into HAPI (`PUT` with Synthea IDs, shared bundles first) |
| `ingestion/chunker.py` | FHIR resources → readable, citable chunks (+ one history chunk per lab/vital) |
| `ingestion/indexer.py` | Embeds chunks and upserts them into the vector store |
| `shared/fhir/` | `FhirClient` interface + HAPI adapter (also for health math / verification later) |
| `shared/settings.py` | Settings from env vars (`DATABASE_URL`, `HAPI_URL`, `DATA_DIR`, ...) |
| `domains/retrieval/models.py` | `Chunk`, `RetrievedChunk` |
| `domains/retrieval/embeddings/` | `Embedder` interface + fastembed adapter |
| `domains/retrieval/store/` | `ChunkStore` interface + pgvector adapter (schema, upsert, search, get) |
