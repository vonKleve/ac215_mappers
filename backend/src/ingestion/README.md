# Ingestion

Turns raw FHIR bundles (Synthea / Coherent) into the two stores MAP reads from. What the
dataset is, its quirks, and why it is built this way: [`docs/DATA.md`](../../../docs/DATA.md).

```text
data/raw/<dataset>/fhir/*.json
   ├── load-hapi ──► HAPI FHIR (hapi_db)          system of record: exact, structured queries
   └── chunk ─────► data/processed/<dataset>/chunks.jsonl
                      └── index ──► pgvector (ehr_db.chunks)   semantic search, one patient at a time
```

Data never goes into git (`data/` is ignored). It is downloaded by script and versioned with DVC.

## Run it

From the repo root, with `docker compose up -d` running. (`-T` avoids a terminal error in Git
Bash on Windows and is harmless elsewhere.)

```bash
docker compose exec -T app python -m cli.ingest all --limit 5                 # quick test: 5 patients
docker compose exec -T app python -m cli.ingest all --dataset my-subset --patients <id> <id>   # only these patients
docker compose exec -T app python -m cli.ingest all                           # all of synthea-boston-v2 (the default)
docker compose --profile seed run --rm --no-deps ingestion python -m cli.ingest download-coherent --dry-run   # what would download
docker compose --profile seed run --rm --no-deps ingestion python -m cli.ingest download-coherent             # ~6.6 GB, safe to re-run
docker compose exec -T app python -m cli.ingest all --dataset coherent-11-07-2022 --fhir-dir data/raw/coherent/fhir   # Coherent (~1.5 h the first time)
docker compose exec -T app python -m cli.ingest stats
docker compose exec -T app python -m cli.ingest search --list-patients
docker compose exec -T app python -m cli.ingest search --patient "Rosario Ortiz" "How has my cholesterol changed?"
```

The default dataset is `synthea-boston-v2`, read from `data/raw/synthea-boston-v2/fhir` (create it
with `docker compose --profile seed up ingestion`, see [`synthea/README.md`](../../../synthea/README.md));
pass `--dataset` and `--fhir-dir` for any other dataset, as for Coherent above.
`all` = `load-hapi`, then `chunk`, then `index`; each also runs on its own. Every step is safe to
re-run: patients already in HAPI and chunks already embedded are skipped, so an interrupted run
picks up where it stopped. After changing the chunker, run `index --reset` so changed chunks are
re-embedded. The embedding models (MiniLM about 90 MB, bge-base about 210 MB) are downloaded when the image
is built, into `/models` (see `backend/Dockerfile`). To index with bge-base, add
`-f compose.yaml -f compose.bge.yaml` to the compose commands; it writes to its own database,
`ehr_db_bge` (create it once: `docker compose exec -T postgres psql -U postgres -c "CREATE DATABASE ehr_db_bge;"`).

In the cloud, the Cloud Run job `ingestion` runs the same `all` command for the 5 demo patients,
with bge-base, into `ehr_db_bge` ([cloud runbook, step 5](../../../docs/runbooks/cloud.md#5-load-the-data)).

## Data contract

### HAPI: every record, exact

Standard FHIR R4 resources exactly as Synthea produced them, with three differences:

- **IDs are Synthea's own UUIDs,** not numbers HAPI assigned.
- **Left out:** `Claim`, `ExplanationOfBenefit` (billing) and `Provenance` (audit trail).
- **Also loaded:** the shared organizations and practitioners that patient records point to.

Base URL: `http://localhost:8080/fhir` (`http://hapi:8080/fhir` from inside the containers).

### pgvector: `ehr_db.chunks`

One row per chunk.

| Column | Type | Meaning |
|---|---|---|
| `id` | text, key with `dataset` | What MAP cites; see [chunk IDs](#chunk-ids) |
| `patient_id` | text, indexed | The patient's UUID. Every search filters on it. |
| `resource_type` | text | FHIR type, or `ObservationSeries` for a history chunk |
| `date` | date | When it happened; null if the record has no date |
| `text` | text | The readable sentence: what is embedded and what the LLM reads |
| `source_ids` | text[] | HAPI record IDs the chunk was built from (every reading's Observation ID for a history chunk) |
| `dataset` | text, key with `id` | Version tag, e.g. `synthea-boston-v2`. Datasets that share patients keep their own rows |
| `embedding` | vector(384) or vector(768) | `sentence-transformers/all-MiniLM-L6-v2` (384, the default) or `BAAI/bge-base-en-v1.5` (768, with `compose.bge.yaml`, in its own database `ehr_db_bge`); changing the model means re-indexing |

`ehr_db.chunk_datasets` has one row per indexed dataset: `dataset`, `embedding_model`,
`chunk_count`, `indexed_at`. Don't create other tables with these two names in `ehr_db`.

The same records are in `data/processed/<dataset>/chunks.jsonl` (minus the embedding), with a
`manifest.json` recording the source folder, counts by type and build time.

### Chunk IDs

| Form | Meaning |
|---|---|
| `<fhir id>` | One FHIR record (the usual case) |
| `<fhir id>#0`, `<fhir id>#1`, ... | Parts of a long clinical note |
| `<fhir id>#file` | A file linked from a record that also holds a note |
| `series:<patient id>:<lab-name>` | History chunk: every reading of one lab or vital |

### The ID rule

**Every ID in `source_ids` exists in HAPI.** To check a citation, fetch it:
`GET /fhir/<type>/<id>`, where the type is the chunk's `resource_type`, or `Observation` for an
`ObservationSeries`. Always use `source_ids` for lookups; never parse the `id` column.

### Chunk text, by type

Real examples where shown with values; otherwise the format.

| Type | Text |
|---|---|
| Patient | `Patient: Abe Frami, gender male, born 1925-11-14, died 2008-03-22` |
| Observation | `laboratory on 2004-03-04: Total Cholesterol = 155.78 mg/dL` |
| Observation with parts | `<category> on <date>: Blood Pressure. Systolic Blood Pressure: <n> mm[Hg]; Diastolic Blood Pressure: <n> mm[Hg]` |
| ObservationSeries | `History of <lab> (<unit>) for this patient: N readings from <date> to <date>.` then one line per reading: `<date>: <value> <unit> [Observation/<id>]` |
| Condition | `Condition: <name>, status <status>, onset <date>` (+ `, resolved <date>`) |
| Encounter | `Encounter on <date>: <visit type> (<class>)` (+ `, reason: <reason>`) |
| MedicationRequest | `Medication prescribed on <date>: <drug>, status <status>` (+ `, reason: <condition>`) |
| Procedure, Immunization | `Procedure on <date>: <name>`, `Immunization on <date>: <vaccine>` |
| DiagnosticReport (note) | `Clinical note (<note type>) dated <date>:` then the decoded note text |
| ImagingStudy | `Imaging study on <date>: <procedure> (<modality> of <body site>)` |
| Anything else | `<Type> on <date>: <best available label>` |

### Querying

**HAPI** (paste into a browser, or use curl):

```text
/fhir/Patient/<patient id>
/fhir/Observation?patient=<patient id>&code=http://loinc.org|2093-3&_sort=date   # total cholesterol, oldest first
/fhir/Condition?patient=<patient id>
/fhir/Patient/<patient id>/$everything                                            # the whole record
/fhir/Patient?_summary=count                                                      # how many patients
```

**pgvector** (`docker compose exec -T postgres psql -U postgres -d ehr_db -c "<sql>"`):

```sql
SELECT id, date, text FROM chunks
 WHERE patient_id = '<patient id>' AND resource_type = 'ObservationSeries';
SELECT * FROM chunk_datasets;
```

**Python**, through the interfaces:

```python
from adapters.embeddings.fastembed_embedder import FastEmbedEmbedder
from adapters.fhir.hapi_client import HapiFhirClient
from adapters.store.chunk_store import PgVectorStore
from application.settings import get_settings

s = get_settings()
store = PgVectorStore(s.database_url)
embedder = FastEmbedEmbedder(s.embedding_model, s.model_cache_dir)
fhir = HapiFhirClient(s.hapi_url)

hits = store.search("<patient id>", embedder.embed_query("How has my cholesterol changed?"), k=5)
for h in hits:
    print(h.id, h.date, h.distance, h.text)

# Verify the first citation against HAPI
h = hits[0]
rtype = "Observation" if h.resource_type == "ObservationSeries" else h.resource_type
record = fhir.read(rtype, h.source_ids[0])     # None if it doesn't exist
```

`store.search` requires a patient ID and never returns another patient's chunks: that is the
privacy boundary. `store.get(ids)` looks chunks up by ID; `resource_types=[...]` narrows a search,
e.g. `["ObservationSeries"]` for trend questions. `dataset="synthea-boston-v2"` limits it to one
dataset (omit it to search all of them; the CLI flag is `--dataset`). Both filters are applied
before the top-k, so you still get up to k results from the rows that match.

## Design decisions

- **Same IDs everywhere.** Synthea bundles ask the server to assign new IDs (`POST`). The loader
  rewrites each entry to `PUT <Type>/<id>`, so HAPI keeps Synthea's IDs, and re-running the load
  updates records instead of duplicating them.
- **Shared bundles first,** because patient bundles point to them by identifier. Files without a
  patient UUID in the name (`organizations.json`, `practitioners.json`, or Synthea's
  `hospitalInformation*` / `practitionerInformation*`) are treated as shared.
- **Same coverage in both stores.** The skipped types are neither loaded nor chunked, and `all`
  leaves out of the chunks any patient that failed to load, so every citation resolves in HAPI.
- **Datasets are tagged** on every chunk, and `chunk_datasets` records the model used. The
  default dataset is the Synthea Boston pilot, `synthea-boston-v2`. The one-off compose job
  `docker compose --profile seed up ingestion` generates it and loads 5 of its patients as
  `synthea-boston-v2-demo` (see [`synthea/README.md`](../../../synthea/README.md)).
- **Choosing patients.** `--patients` (on `load-hapi`, `chunk` and `all`) keeps only the bundles
  whose file name holds one of the given patient IDs, plus the shared bundles. The loader and the
  chunker select through the same function (`ordered_files`), so HAPI and the chunks always hold
  the same patients; an unknown ID stops the run before anything is loaded. Coherent (`coherent-11-07-2022`) can be
  indexed alongside it with `--dataset` and `--fhir-dir`.
- **Exact search per patient.** No approximate vector index: each search scans only one patient's
  rows (via the `patient_id` index), which is fast and never silently returns fewer than k results.
- **Embeddings** run on CPU with fastembed (ONNX, no API key), inside the container. A pgvector
  column holds one vector size, so each model gets its own database: `ehr_db` for MiniLM,
  `ehr_db_bge` for bge-base. `index --reset` re-embeds a dataset with the same model; it can't
  change the model.

## Tests

- **Unit tests** (`backend/tests/unit/test_ingestion_*.py`, `test_ingest_cli.py`): the loader, chunker,
  indexer and command line on a small Synthea-shaped folder, `backend/tests/fixtures/ingestion/fhir`
  (2 patients and the shared bundles), with HAPI, the vector store and the embedding model faked
  (`backend/tests/unit/ingestion_fixture.py`; the fake HAPI applies a transaction as the server does).
- **The store's SQL** (`backend/tests/integration/test_chunk_store_postgres.py`): on a real Postgres with
  pgvector, each test in a database of its own; set `MAP_TEST_DATABASE_URL` (CI's backend job has one).
- **The image:** CI's System job loads the e2e fixture patient with the ingestion image itself.

## Code map

| File | What it does |
|---|---|
| `cli/ingest.py` | The command line (`python -m cli.ingest ...`): arguments and printed output only |
| `cli/coherent_download.py` | Downloads the Coherent subset (FHIR + DICOM + DNA) from the public S3 bucket |
| `application/ingest.py` | The use cases the command line calls: load-hapi, chunk, index, all, stats, search |
| `application/wiring.py` | Builds the concrete store, embedder and HAPI client from the settings |
| `ingestion/fhir_loader.py` | Loads bundles into HAPI (`PUT` with Synthea IDs, shared bundles first) |
| `ingestion/chunker.py` | FHIR resources → readable, citable chunks, plus one history chunk per lab/vital |
| `ingestion/indexer.py` | Embeds chunks and upserts them into the vector store |
| `ingestion/ports.py` | `FhirClient` interface: what ingestion needs from a FHIR server |
| `application/settings.py` | Settings from env vars (`DATABASE_URL`, `FHIR_SERVER_URL`, `DATA_DIR`, `EMBEDDING_MODEL`, `MODEL_CACHE_DIR`) |
| `domains/retrieval/chunks.py` | `Chunk`, `RetrievedChunk` |
| `domains/retrieval/embeddings/base.py` | `Embedder` interface |
| `domains/retrieval/store/base.py` | `ChunkStore` interface |
| `adapters/fhir/hapi_client.py` | `HapiFhirClient`: the `FhirClient` over HTTP (httpx) |
| `adapters/embeddings/fastembed_embedder.py` | `FastEmbedEmbedder`: the `Embedder` with fastembed |
| `adapters/store/chunk_store.py` | `PgVectorStore`: the `ChunkStore` in Postgres/pgvector (schema, upsert, search, get) |
