# Medical Assistant Project (MAP)

MAP is a course project for evidence-grounded questions over synthetic clinical
records. The current v0 RAG path is intentionally small: it retrieves only from
the requested patient's indexed records, produces an extractive draft, and
returns the evidence and provenance used for every answer statement.

---

## Technical Stack & Architecture

* **Backend Engine:** FastAPI (Python 3.14) managed with [`uv`](https://astral.sh/uv)
* **Clinical Record Store:** HAPI FHIR JPA Server (HL7 FHIR R4 standard)
* **Database & Vector Store:** PostgreSQL 18 with `pgvector`
* **Workflow Engine:** Deterministic domain orchestration (v0)
* **Containerization:** Multi-stage Docker & Docker Compose

---

## Directory Structure

```text
ac215_mappers/
├── .devcontainer/         # VS Code Remote Development container specs
├── app/                   # FastAPI routing, API endpoints, and middleware
├── domains/               # Self-contained Domain-Driven Design (DDD) modules
│   ├── explainer/         # Plain-language clinical explanation generators
│   ├── health_math/       # Deterministic medical calculators & clinical rules
│   ├── planner/           # Task decomposition & agentic execution planning
│   ├── retrieval/         # Vector search & RAG embedding query pipelines
│   ├── summariser/        # EHR chart & longitudinal summary generators
│   └── verification/      # Veracity circuit-breaker & source NLI checkers
├── engine/                # LangGraph state graph and workflow execution engine
├── ingestion/             # EHR data ingestion & Synthea bundle parsers
├── demo/                  # Fictional demo data seeder for the local RAG demo
├── scripts/               # Postgres init: databases, users, and the ehr_db schema
├── shared/                # Core primitives, shared schemas, and base utilities
├── tests/                 # Unit and integration test suites
├── compose.yaml           # Multi-container orchestrator (Postgres, HAPI FHIR, RAG app)
├── Dockerfile             # Fast, multi-stage Python runtime image
├── pyproject.toml         # uv workspace root (members: backend/, frontend/) and pytest config
└── uv.lock                # Deterministic dependency lockfile
```

---

## Installation
### Prerequisites
Before starting, ensure you have installed:
* [Git](https://git-scm.com/)
* [Docker Desktop](https://www.docker.com/products/docker-desktop/) or OrbStack
* [uv](https://astral.sh/uv) *(only required for local non-Docker development)*

### Setting Up
This will pull the git repo:
```
git clone https://github.com/vonKleve/ac215_mappers.git
cd ac215_mappers
```

### Run the v0 RAG demo

The demo contains three entirely fictional chunks for `patient-a` and
`patient-b`. It does not load Coherent, MIMIC-IV, DICOM, DNA, or other patient
data.

1. Start PostgreSQL. The host port defaults to `5433` because port `5432` is
   commonly already occupied; containers still connect to PostgreSQL on port
   `5432`.

```powershell
docker compose up -d postgres
```

2. Apply the retrieval schema and seed the fictional records:

```powershell
uv run --python 3.14 python -m demo.seed_rag_demo
```

The seeder targets only the local Compose database by default. It refuses a
non-loopback host unless `--allow-remote` is supplied explicitly.

3. Start the complete application:

```powershell
docker compose up --build -d
```

4. Query a patient:

```powershell
$body = @{
  prompt = "What was the patient's blood pressure?"
  patient_id = "patient-a"
} | ConvertTo-Json

Invoke-RestMethod `
  -Uri http://localhost:8000/api/v1/rag/query `
  -Method Post `
  -ContentType "application/json" `
  -Body $body
```

The response has `status`, an extractive `answer`, an `evidence` array, and
`query_metadata`. Each answer bullet ends with an evidence identifier. The
search returns only chunks of the requested `patient_id`.

Local endpoints:

- Swagger: http://localhost:8000/docs
- ReDoc: http://localhost:8000/redoc
- HAPI FHIR: http://localhost:8080/fhir/swagger-ui/

### Run tests

Start PostgreSQL first, then run:

```powershell
$env:TEST_DATABASE_URL = "postgresql://postgres:mysecretpassword@localhost:5433/ehr_db"
uv run --python 3.14 python -m pytest -q
docker compose config -q
```

The integration tests create isolated test tables. The end-to-end test creates
and drops its own PostgreSQL schema, so it does not remove an already-seeded
local demo.

### RAG ownership and ingestion contract

This branch owns query embedding, index compatibility checks, patient
filtering, pgvector retrieval, bounded context construction, extractive
drafting, citations, API wiring, and the local demo.

Eric's ingestion work owns transforming the approved synthetic dataset into
retrievable chunks. It should write or expose data matching
[`scripts/ehr-db-schema.sql`](scripts/ehr-db-schema.sql):

- `rag_index_metadata` records the dataset/index version and exact embedding
  signature.
- `rag_chunks` stores text, vector, patient identifier, FHIR-oriented
  provenance, dataset/index version, and optional metadata.
- The ingestion embedding model, revision, dimension, normalization, and metric
  must exactly match the query embedder. The v0 defaults are
  `map-token-hash`, revision `v1`, 128 dimensions, L2 normalization, and cosine
  similarity.

If Eric's physical tables differ, keep this logical contract and replace the
retrieval table/view configuration (`RAG_CHUNKS_TABLE` and
`RAG_INDEX_METADATA_TABLE`) rather than duplicating ingestion in the RAG
domain.

### v0 limitations

- Only indexed text is retrieved; DICOM images and genomic data are not
  interpreted.
- The answerer is extractive and deterministic. It is not a medical diagnosis
  or treatment recommendation.
- There is no authentication or authorization. Any caller can query any
  `patient_id`.
- `source_reference` identifies the originating FHIR-style resource. The
  fictional demo deliberately leaves `source_uri` empty because it does not
  create corresponding resources in HAPI.
- The local token-hash embedder is reproducible for integration work, not a
  clinically validated semantic embedding model.
- Self-RAG, external LLM generation, reranking, multimodal retrieval, and cloud
  provisioning are deferred beyond v0.

---

## Coding Practices
This project adheres to Domain-Driven Design (DDD) and Hexagonal Architecture principles:
- Explicit Entrypoints: Each sub-domain inside domains/ must define concise entrypoint classes exposing its core functionality. Keep the surface area of entrypoints minimal.
- Interface First (ABC): Entrypoints must inherit from Python's abc.ABC. Define the abstract contract first before implementing real logic in concrete adapters.
- Decoupled External Calls: Always consume interfaces when interacting across domain boundaries or querying external stores (e.g., FHIR, Postgres, LLM providers).
- Layers (backend/src): entrypoints `api/` (HTTP) and `cli/` (command line) only parse input and format output, and call `application/`.
- `application/` holds the use cases (`answer.py`, `ingest.py`), the settings, and `wiring.py`, the only place that builds concrete adapters (stores, embedders, the HAPI client).
- Below it: `adapters/` (the concrete classes that talk to Postgres/pgvector, fastembed and HAPI over HTTP), then `ingestion/` (load, chunk, index), then `domains/` (retrieval logic and the ports: `ChunkStore`, `Embedder`, `EvidenceStore`, `QueryEmbedder`), then `shared/` (the `FhirClient` port). A layer imports only the layers below it.
- Ports live in `domains/` and `shared/`; `adapters/` implements them, and only `application/wiring.py` builds adapters: `api/` and `cli/` never import `adapters/` directly, and `ingestion/`, `domains/` and `shared/` never import it at all.
- These rules are enforced by import-linter (`[tool.importlinter]` in backend/pyproject.toml): `uv run lint-imports` from backend/, and `backend/tests/test_architecture.py` runs it with the tests.

---

## Cleaning Up Locally

Unmounting the infra (either/or):
```
docker compose down
docker compose down -v  # will clean up the volumes too
```

Rebuilding (either/or):
```
docker compose up --build -d
docker compose build 
```

Running something in particular:
```
docker compose up app
docker compose up app --build -d
```

Logs: 
```
docker compose logs app
```
