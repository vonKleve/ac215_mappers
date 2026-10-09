# MAP v0 RAG Pipeline Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the repository's mock RAG endpoint with a locally runnable, patient-scoped pgvector retrieval pipeline that returns evidence-bound draft answers and provenance.

**Architecture:** Keep the FastAPI/domain structure already in the repository. `RAGEngine` orchestrates interface-based query embedding, patient-filtered evidence search, bounded context assembly, and an extractive draft answer; PostgreSQL, environment configuration, and HTTP are adapters. Eric's ingestion is consumed through a documented `rag_chunks`/index-metadata contract rather than duplicated.

**Tech Stack:** Python 3.14, FastAPI, Pydantic, psycopg 3, PostgreSQL 18, pgvector, pytest, Docker Compose, uv.

**Spec:** `docs/superpowers/specs/2026-10-08-rag-pipeline-design.md`

## Global Constraints

- Work only on `feature/rag-pipeline`; do not push or merge to `master`.
- Use the Coherent/Synthea synthetic-data assumptions from the spec; do not read or copy raw DICOM, DNA, or patient data into tests.
- Patient authorization must be checked before embedding and repeated inside the SQL query.
- Retrieval embeddings must match the index model ID, revision, dimension, normalization, and cosine metric.
- Missing or weak evidence returns `insufficient_evidence`; it never creates a clinical claim.
- Every answered statement includes a stable evidence identifier and FHIR-oriented provenance.
- v0 uses a deterministic extractive answerer and a deterministic local embedding adapter; external LLMs and cloud deployment are out of scope.
- Eric owns production ingestion; this branch provides only the retrieval schema contract and test/demo fixtures.

## Review Focus

- A requested patient absent from `AccessScope.allowed_patient_ids` must be rejected before the embedder or store executes; Task 1 pins this.
- A high-scoring row for another patient must remain invisible even when the requested patient's row scores lower; Task 3 pins this against real PostgreSQL.
- A query embedder incompatible with the stored index metadata must fail closed instead of returning nonsense rankings; Tasks 1 and 2 pin this.
- Empty, whitespace-only, oversized, and malformed API inputs must produce validation errors without internal details; Task 4 pins this.
- Database/configuration failures must map to HTTP 503 without leaking credentials or raw exception text; Task 4 pins this.

---

### Task 1: Retrieval Domain Contract and Orchestration

**Files:**
- Modify: `pyproject.toml`
- Modify: `uv.lock`
- Create: `domains/retrieval/models.py`
- Create: `domains/retrieval/errors.py`
- Create: `domains/retrieval/interfaces.py`
- Create: `domains/retrieval/context.py`
- Create: `domains/retrieval/answerer.py`
- Modify: `domains/retrieval/service.py`
- Create: `tests/unit/test_rag_engine.py`
- Create: `tests/unit/test_context_and_answerer.py`

**Interfaces:**
- Consumes: no new project interfaces.
- Produces: `AccessScope`, `RetrievalRequest`, `IndexMetadata`, `EvidenceItem`, `QueryMetadata`, `RAGResponse`, `QueryEmbedder`, `EvidenceStore`, `DraftAnswerer`, `ContextBuilder.build(evidence)`, and `RAGEngine.query(request, access_scope)`.

- [ ] **Step 1: Add and lock test dependencies**

Add `pytest>=8.3` and `httpx>=0.28` under `[dependency-groups].dev`, run `uv lock`, and verify `uv run pytest --version` exits successfully.

- [ ] **Step 2: Write failing orchestration tests**

Add tests proving that `RAGEngine.query` rejects an unauthorized patient before the embedder/store are called, rejects incompatible index metadata, returns `insufficient_evidence` for no results, and returns an evidence-bound answer for valid results.

- [ ] **Step 3: Run the orchestration tests and confirm RED**

Run: `uv run pytest tests/unit/test_rag_engine.py -q`  
Expected: collection fails because the new domain types and interfaces do not exist.

- [ ] **Step 4: Implement the domain types, errors, interfaces, and minimal engine**

Use these signatures:

```python
class QueryEmbedder(ABC):
    @property
    def metadata(self) -> IndexMetadata: ...
    def embed(self, text: str) -> list[float]: ...

class EvidenceStore(ABC):
    def get_index_metadata(self, dataset_id: str, index_version: str) -> IndexMetadata: ...
    def search(self, *, query_embedding: list[float], patient_id: str,
               allowed_patient_ids: frozenset[str], dataset_id: str,
               index_version: str, top_k: int, min_score: float) -> list[EvidenceItem]: ...

class DraftAnswerer(ABC):
    def answer(self, prompt: str, evidence: list[EvidenceItem]) -> str: ...

class RAGEngine:
    def query(self, request: RetrievalRequest, access_scope: AccessScope) -> RAGResponse: ...
```

Compatibility compares model ID, revision, dimension, normalization, and metric exactly. Authorization occurs before `get_index_metadata`, embedding, or search.

- [ ] **Step 5: Run orchestration tests and confirm GREEN**

Run: `uv run pytest tests/unit/test_rag_engine.py -q`  
Expected: all tests pass.

- [ ] **Step 6: Write failing context and answerer tests**

Test stable first-occurrence deduplication by `chunk_id`, whole-item character budgeting, `insufficient_evidence` behavior through the engine, and one `[evidence_id]` citation for every extractive bullet.

- [ ] **Step 7: Run context/answerer tests and confirm RED**

Run: `uv run pytest tests/unit/test_context_and_answerer.py -q`  
Expected: tests fail because concrete `ContextBuilder` and `ExtractiveDraftAnswerer` behavior is missing.

- [ ] **Step 8: Implement the context builder and extractive answerer**

`ContextBuilder(max_characters: int).build(evidence)` keeps complete items in ranked order, removes repeated `chunk_id` values, and stops before exceeding the budget. `ExtractiveDraftAnswerer.answer` emits `Based on the indexed record:` followed by evidence text bullets ending in `[evidence_id]`.

- [ ] **Step 9: Run all Task 1 tests and confirm GREEN**

Run: `uv run pytest tests/unit/test_rag_engine.py tests/unit/test_context_and_answerer.py -q`  
Expected: all tests pass.

- [ ] **Step 10: Commit**

```bash
git add pyproject.toml uv.lock domains/retrieval tests/unit
git commit -m "feat: add patient-scoped RAG domain pipeline"
```

### Task 2: Deterministic Local Query Embedding

**Files:**
- Create: `domains/retrieval/embeddings/provider.py`
- Modify: `domains/retrieval/embeddings/__init__.py`
- Create: `tests/unit/test_embedding_provider.py`

**Interfaces:**
- Consumes: `IndexMetadata` and `QueryEmbedder` from Task 1.
- Produces: `TokenHashEmbeddingProvider(model_id, revision, dimension)` implementing `QueryEmbedder` with normalized deterministic vectors and metadata metric `cosine`.

- [ ] **Step 1: Write failing embedding tests**

Test deterministic output, exact configured dimension, L2 norm of 1.0 for non-empty text, shared-token positive similarity, distinct model metadata, and rejection of whitespace-only input.

- [ ] **Step 2: Run the embedding tests and confirm RED**

Run: `uv run pytest tests/unit/test_embedding_provider.py -q`  
Expected: collection fails because `TokenHashEmbeddingProvider` does not exist.

- [ ] **Step 3: Implement the token-hash provider**

Tokenize lower-cased alphanumeric terms, hash each token with SHA-256 into one vector bucket and sign bit, accumulate counts, and L2-normalize. Defaults are model ID `map-token-hash`, revision `v1`, dimension `128`, normalization `l2`, and metric `cosine`.

- [ ] **Step 4: Run Task 2 tests and the unit suite**

Run: `uv run pytest tests/unit -q`  
Expected: all unit tests pass.

- [ ] **Step 5: Commit**

```bash
git add domains/retrieval/embeddings tests/unit/test_embedding_provider.py
git commit -m "feat: add deterministic local embedding provider"
```

### Task 3: Patient-Filtered pgvector Adapter

**Files:**
- Create: `domains/retrieval/store/pgvector_store.py`
- Modify: `domains/retrieval/store/__init__.py`
- Create: `scripts/rag-retrieval-contract.sql`
- Create: `tests/integration/test_pgvector_store.py`

**Interfaces:**
- Consumes: `EvidenceStore`, `IndexMetadata`, `EvidenceItem`, and 128-dimensional vectors from Tasks 1-2.
- Produces: `PgVectorEvidenceStore(db_url, chunks_table="rag_chunks", metadata_table="rag_index_metadata")` and the physical retrieval contract Eric can map to.

- [ ] **Step 1: Write the SQL contract and failing integration tests**

The test creates isolated `test_rag_chunks` and `test_rag_index_metadata` tables, inserts two patients plus metadata, and proves metadata loading, ranking, dataset/index filtering, deterministic tie order, and cross-patient exclusion even when the excluded row has the best score.

- [ ] **Step 2: Start PostgreSQL and confirm integration tests are RED**

Run: `docker compose up -d postgres`  
Expected: PostgreSQL becomes healthy.  
Run: `uv run pytest tests/integration/test_pgvector_store.py -q`  
Expected: collection fails because `PgVectorEvidenceStore` does not exist.

- [ ] **Step 3: Implement the pgvector store**

Validate table names against `^[A-Za-z_][A-Za-z0-9_]*$`, quote them with `psycopg.sql.Identifier`, encode vectors as finite numeric literals, and use parameterized SQL. Search predicates include requested patient, `patient_id = ANY(allowed_patient_ids)`, dataset ID, index version, minimum cosine similarity, and bounded limit; order by cosine distance then `chunk_id`.

- [ ] **Step 4: Run Task 3 tests and confirm GREEN**

Run: `uv run pytest tests/integration/test_pgvector_store.py -q`  
Expected: all integration tests pass.

- [ ] **Step 5: Run the full suite**

Run: `uv run pytest -q`  
Expected: all tests pass.

- [ ] **Step 6: Commit**

```bash
git add domains/retrieval/store scripts/rag-retrieval-contract.sql tests/integration
git commit -m "feat: add patient-filtered pgvector retrieval"
```

### Task 4: Configuration and FastAPI Endpoint

**Files:**
- Create: `shared/config.py`
- Modify: `app/api/dependencies.py`
- Modify: `app/api/v1/rag.py`
- Create: `tests/api/test_rag_api.py`
- Create: `tests/unit/test_config.py`
- Modify: `compose.yaml`

**Interfaces:**
- Consumes: `RAGEngine`, `AccessScope`, `RetrievalRequest`, `RAGResponse`, `TokenHashEmbeddingProvider`, `ExtractiveDraftAnswerer`, and `PgVectorEvidenceStore`.
- Produces: `RAGSettings.from_env()`, server-side demo scope dependency, constructed engine dependency, and the final `POST /api/v1/rag/query` contract.

- [ ] **Step 1: Write failing settings tests**

Test defaults, comma-separated demo patient parsing, invalid numeric bounds, missing/empty authorization scope, and prevention of unsupported embedding settings.

- [ ] **Step 2: Run settings tests and confirm RED**

Run: `uv run pytest tests/unit/test_config.py -q`  
Expected: collection fails because `RAGSettings` does not exist.

- [ ] **Step 3: Implement validated environment settings**

Use an immutable dataclass with defaults: dataset `coherent-synthea`, index `v0`, model `map-token-hash`, revision `v1`, dimension `128`, top-k `5` bounded `1..20`, minimum score `0.0` bounded `-1..1`, and context budget `6000` bounded `256..20000`. An empty `DEMO_ALLOWED_PATIENT_IDS` raises `ConfigurationError`.

- [ ] **Step 4: Run settings tests and confirm GREEN**

Run: `uv run pytest tests/unit/test_config.py -q`  
Expected: all tests pass.

- [ ] **Step 5: Write failing API tests**

Override FastAPI dependencies with a real in-memory domain engine and test: answered response schema, insufficient evidence, unauthorized patient as 403, missing scope/configuration as 503, database/index failures as sanitized 503, and prompt length/whitespace validation as 422.

- [ ] **Step 6: Run API tests and confirm RED**

Run: `uv run pytest tests/api/test_rag_api.py -q`  
Expected: tests fail against the current mock endpoint contract.

- [ ] **Step 7: Wire the endpoint and dependencies**

Require `prompt` length `1..4000` after whitespace stripping, require `patient_id`, bound `top_k` to `1..20`, obtain `AccessScope` only from the dependency, and map domain/configuration/database errors without returning raw exception text. Add the v0 environment variables to `rag-app` in Compose.

- [ ] **Step 8: Run API tests and full suite**

Run: `uv run pytest tests/api/test_rag_api.py -q`  
Expected: all API tests pass.  
Run: `uv run pytest -q`  
Expected: all tests pass.

- [ ] **Step 9: Validate Compose and commit**

Run: `docker compose config -q`  
Expected: exit code 0 with no output.

```bash
git add shared/config.py app/api compose.yaml tests/api tests/unit/test_config.py
git commit -m "feat: expose the grounded RAG API"
```

### Task 5: Local Demo Documentation and End-to-End Verification

**Files:**
- Modify: `README.md`
- Create: `docs/rag-cloud-design.md`
- Create: `scripts/__init__.py`
- Create: `scripts/seed-rag-demo.py`
- Create: `tests/integration/test_rag_end_to_end.py`

**Interfaces:**
- Consumes: all public interfaces from Tasks 1-4 and `rag-retrieval-contract.sql`.
- Produces: a clearly labelled synthetic demo seeder, reproducible local walkthrough, cloud mapping document, and end-to-end proof from request through pgvector to evidence response.

- [ ] **Step 1: Write the failing end-to-end test**

Seed only fictional `patient-a`/`patient-b` rows with the token-hash provider, construct the real engine/store, query patient A, and assert the answer cites only patient A while a query for patient B under patient A's scope raises `AuthorizationError`.

- [ ] **Step 2: Run the end-to-end test and confirm RED**

Run: `uv run pytest tests/integration/test_rag_end_to_end.py -q`  
Expected: test fails because the reusable demo seeder does not exist.

- [ ] **Step 3: Implement the synthetic demo seeder**

`scripts/seed-rag-demo.py` applies the retrieval contract and upserts a small fictional dataset using `TokenHashEmbeddingProvider`. It accepts `--database-url`, defaults only to the local Compose database, and refuses non-loopback database hosts unless `--allow-remote` is explicitly passed.

- [ ] **Step 4: Run integration and full test suites**

Run: `uv run pytest tests/integration -q`  
Expected: all integration tests pass.  
Run: `uv run pytest -q`  
Expected: all tests pass.

- [ ] **Step 5: Document local use, ownership boundaries, limitations, and cloud design**

README instructions cover starting Compose, applying/seeding the demo, setting demo scope, calling `/api/v1/rag/query`, running tests, and replacing the retrieval view with Eric's ingestion schema. `docs/rag-cloud-design.md` maps the container, vector DB, HAPI, images, secrets, logging, and private networking to GCP without provisioning resources.

- [ ] **Step 6: Verify the application container and API**

Run: `docker compose up --build -d`  
Expected: `postgres`, `hapi-fhir`, and `rag-app` become healthy.  
Run the demo seeder, then call the API for `patient-a`.  
Expected: HTTP 200, `status="answered"`, at least one evidence item, and no patient-B evidence.

- [ ] **Step 7: Run final checks and commit**

Run: `uv run pytest -q`  
Expected: all tests pass.  
Run: `docker compose config -q`  
Expected: exit code 0.  
Run: `git diff --check origin/master...HEAD`  
Expected: exit code 0.

```bash
git add README.md docs/rag-cloud-design.md scripts/__init__.py scripts/seed-rag-demo.py tests/integration/test_rag_end_to_end.py
git commit -m "docs: add the local RAG demo and cloud design"
```
