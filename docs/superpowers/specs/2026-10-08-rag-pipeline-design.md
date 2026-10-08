# MAP v0 RAG Pipeline Design

**Status:** Proposed for team review  
**Owner:** Andy  
**Date:** 2026-10-08  
**Target branch:** `feature/rag-pipeline`

## 1. Purpose

This document defines the first working Retrieval-Augmented Generation (RAG) pipeline for the Medical Assistant Project (MAP). It combines the Milestone 2 scope, the current GitHub repository, the Coherent synthetic dataset decision, and the team's latest work split.

The v0 deliverable is deliberately small: run a patient-scoped evidence retrieval pipeline locally, expose it through the existing FastAPI endpoint, return traceable source information, and document a possible GCP deployment. Cloud deployment, production authentication, image interpretation, genomic interpretation, and autonomous Self-RAG loops are not part of v0.

## 2. Inputs and Constraints

### 2.1 Current repository

The repository already provides:

- FastAPI routing in `app/`;
- domain placeholders in `domains/`;
- PostgreSQL 18 with pgvector;
- a HAPI FHIR R4 server backed by a separate PostgreSQL database;
- Docker Compose for local execution;
- an existing `POST /api/v1/rag/query` endpoint;
- a mock `RAGEngine` that currently checks pgvector connectivity and returns a fake answer and source.

The implementation will extend this structure rather than add a second application or a second vector database.

### 2.2 Dataset

The current development dataset is the Coherent synthetic dataset generated with Synthea. The locally available data contains 171 patients and includes FHIR records, DICOM files, and DNA data. For v0:

- decoded clinical narrative and selected text representations of structured FHIR resources are searchable;
- FHIR resource identity and event dates are preserved as provenance;
- DICOM and DNA artifacts may be referenced in metadata but their pixels or genomic content are not interpreted;
- MIMIC-IV is not required and remains a possible later evaluation dataset after access approval.

### 2.3 Team ownership

The latest team discussion overrides any older task split:

- **Eric:** ingestion into the existing HAPI FHIR server and vector database;
- **Andy:** RAG retrieval, context assembly, answer interface, citations, tests, and documentation;
- **Harold:** intent parser;
- **Alex:** veracity checker and repository infrastructure.

Andy's implementation therefore consumes an ingestion contract. It does not become the production ingestion pipeline and does not own HAPI loading.

### 2.4 Safety and course constraints

- Synthetic data is used for local development.
- Patient scoping is enforced before vector ranking, not after retrieval.
- Every returned clinical claim must be traceable to an evidence item.
- Lack of evidence produces an explicit insufficient-evidence response.
- The output is a draft for the later veracity-checking step, not medical advice.
- Changes remain on a feature branch and go through a reviewed pull request; nothing is pushed directly to `master`.
- Contributors must understand, review, and be able to explain submitted code in accordance with the course AI policy.

## 3. Options Considered

### Option A: Constrained dense retrieval (selected for v0)

Embed the user query with the same model and revision used during ingestion, filter rows by the authorized patient scope and dataset version, rank the remaining chunks by cosine distance, assemble a bounded evidence context, and return a grounded draft with citations.

This is the smallest approach that works with the repository's existing pgvector service and is straightforward to test for patient leakage and source traceability.

### Option B: Hybrid dense plus keyword retrieval

Combine pgvector similarity with PostgreSQL full-text ranking, then fuse the result lists. This can improve exact matching for medication names, laboratory values, dates, and abbreviations. It adds index, tuning, and evaluation work, so it will be added only if the v0 evaluation shows a repeatable dense-retrieval failure.

### Option C: Self-RAG or corrective RAG

Use an LLM to decide whether to retrieve again, critique evidence, or rewrite the query. This adds latency, model dependence, nondeterministic control flow, and overlap with Alex's veracity checker. It is not justified for the first milestone implementation. A bounded corrective step can be reconsidered after the baseline is measured.

## 4. Selected Architecture

```text
Client
  |
  v
FastAPI /api/v1/rag/query
  |-- validate request
  |-- obtain server-side AccessScope
  v
RAGEngine
  |-- QueryEmbedder (same model/revision as ingestion)
  |-- EvidenceStore
  |     `-- PostgreSQL/pgvector query
  |          WHERE patient_id is authorized
  |          AND dataset_id/index_version match
  |-- ContextBuilder (token/character budget, deduplication)
  |-- DraftAnswerer (extractive v0 adapter)
  `-- CitationBuilder
        |
        v
RAGResponse: status + draft answer + evidence + warnings
        |
        v
Future workflow: Alex's veracity checker
```

HAPI remains the canonical structured-record service. The vector store contains retrieval-ready text and enough FHIR provenance to link each result back to its source. v0 does not query HAPI inside the vector ranking loop; a later source resolver can use the stored FHIR identifiers to fetch the full resource.

## 5. Request and Response Contracts

### 5.1 API request

`RAGQueryRequest` contains:

- `prompt`: required non-empty question;
- `patient_id`: required for the patient-specific v0 use case;
- `top_k`: optional and bounded by server configuration.

The API request never defines authorization. A separate dependency supplies an `AccessScope` created by the server. During local synthetic-data development, this dependency uses a clearly labelled demo configuration. It must fail closed when no scope is configured. A future identity provider can replace this adapter without changing the retrieval domain.

### 5.2 Access scope

`AccessScope` contains:

- `subject_id`: authenticated or demo caller identity;
- `allowed_patient_ids`: patient IDs that the caller may access;
- `role`: patient, clinician, or local-demo;
- `purpose`: audit-friendly request purpose.

The requested patient must belong to `allowed_patient_ids`. The store also receives the allowed IDs and includes the filter in the SQL query so unauthorized rows are never retrieved into application memory.

### 5.3 Evidence item

Every `EvidenceItem` contains:

- `evidence_id`;
- `patient_id`;
- `resource_type` and `resource_id`;
- `chunk_id`;
- `text`;
- `event_time`, when present;
- `source_reference`, such as a FHIR resource reference;
- `source_uri`, when a safe resolvable link exists;
- `similarity_score`;
- `dataset_id` and `index_version`;
- non-sensitive metadata required for presentation or debugging.

### 5.4 RAG response

`RAGResponse` contains:

- `status`: `answered` or `insufficient_evidence`;
- `answer`: a draft answer or a clear statement that the indexed record does not support an answer;
- `evidence`: ordered evidence items;
- `warnings`: safety and data-coverage messages;
- `query_metadata`: requested patient, retrieval count, dataset ID, index version, and embedding identity;

The API does not return internal SQL, database credentials, embeddings, or unrestricted paths.

## 6. Ingestion-to-Retrieval Contract

Eric's ingestion may use a different physical table name, but the retrieval adapter requires the following logical view. If the ingestion schema differs, a database view or adapter maps it to this contract.

```text
rag_chunks
  chunk_id          text/uuid primary key
  patient_id        text not null
  content           text not null
  embedding         vector(D) not null
  resource_type     text not null
  resource_id       text not null
  event_time        timestamptz nullable
  source_reference  text not null
  source_uri        text nullable
  dataset_id        text not null
  index_version     text not null
  metadata          jsonb not null default '{}'
```

The database must also expose one row of index metadata containing:

- embedding model ID;
- pinned model revision;
- embedding dimension `D`;
- normalization rule;
- distance metric;
- chunking version;
- dataset ID and index version.

At startup, the query embedder compares its configuration to this metadata and refuses to search when the model identity, revision, dimension, normalization, or distance metric is incompatible. This prevents silently comparing vectors from different embedding spaces.

The v0 ranking query uses cosine distance, an authorized-patient predicate, dataset/index predicates, deterministic tie-breaking by `chunk_id`, and a server-bounded limit. Exact pgvector search is adequate for the initial 171-patient dataset; an approximate index is not required until measurement shows a latency need.

## 7. Answer Strategy

v0 uses an extractive `DraftAnswerer`: it summarizes only the selected evidence with deterministic templates and attaches evidence identifiers to each statement. It does not invent diagnoses, treatment recommendations, or missing measurements. This creates a locally runnable baseline without sending clinical text to an external model or selecting a model before the team resolves model-governance questions.

The answerer is behind an interface so a local or approved hosted LLM can be added later. Any generative adapter must:

- receive only authorized evidence;
- use a prompt that prohibits unsupported claims;
- emit structured claim-to-evidence references;
- preserve the same response contract;
- remain downstream of retrieval and upstream of the veracity checker.

## 8. Code Layout

```text
app/
  api/
    dependencies.py             # construct adapters and demo AccessScope
    v1/rag.py                   # validate HTTP request and map domain errors

domains/retrieval/
  models.py                     # requests, evidence, responses, metadata
  interfaces.py                 # embedder, evidence store, answerer protocols
  service.py                    # RAGEngine orchestration only
  citations.py                  # stable source/citation construction
  context.py                    # deduplication and bounded context assembly
  embeddings/
    provider.py                 # configured query-embedding adapter
  store/
    pgvector_store.py           # parameterized, patient-scoped SQL adapter

shared/
  config.py                     # environment-backed validated settings

tests/
  unit/                         # domain behavior with fakes
  integration/                  # PostgreSQL/pgvector fixture tests
  api/                          # endpoint behavior and error mapping

docs/
  rag-cloud-design.md           # cloud design only, no cloud resources created
```

The domain service depends on interfaces. PostgreSQL, the embedding runtime, FastAPI, and later LLM clients remain adapters at the edge.

## 9. Control Flow

1. FastAPI validates the prompt, patient ID, and bounded `top_k`.
2. A server dependency resolves the caller's `AccessScope`.
3. `RAGEngine` rejects the request if the patient is outside that scope.
4. The query embedder verifies compatibility with the vector index metadata and embeds the prompt.
5. `PgVectorEvidenceStore` performs a parameterized query with patient, dataset, and index filters inside SQL.
6. The context builder removes duplicate chunks and applies a fixed size budget.
7. If no evidence passes the configured threshold, the engine returns `insufficient_evidence` without a clinical answer.
8. Otherwise the v0 answerer creates an evidence-bound draft.
9. The citation builder returns stable FHIR-oriented provenance for every used evidence item.
10. The API serializes the structured response. A later workflow step sends this draft and evidence bundle to the veracity checker.

## 10. Failure Behavior

- Empty or invalid prompt: HTTP 422.
- Missing local access scope: HTTP 503 and fail closed.
- Requested patient outside scope: HTTP 403.
- Embedding/index metadata mismatch: HTTP 503 with a safe configuration message.
- Vector database unavailable: HTTP 503.
- No relevant evidence: HTTP 200 with `insufficient_evidence`.
- Unexpected internal error: HTTP 500 with a request identifier, without leaking credentials or raw exception details.

## 11. Testing and Acceptance Criteria

### Unit tests

- reject out-of-scope patient requests before embedding or store access;
- return insufficient evidence for an empty result set;
- preserve evidence order and provenance;
- deduplicate repeated chunks;
- respect the context budget;
- ensure each answer statement references evidence;
- reject incompatible index metadata.

### Integration tests

- start PostgreSQL with pgvector and a small synthetic fixture;
- retrieve the expected chunk for a known question;
- prove that a higher-scoring chunk from another patient is never returned;
- filter by dataset and index version;
- return stable results under score ties;
- handle database failure as a service-unavailable error.

### API tests

- validate the request schema;
- return 403 for an unauthorized synthetic patient;
- return a structured answered response with sources;
- return a structured insufficient-evidence response;
- never expose connection strings or raw database exceptions.

### Definition of done

The v0 task is complete when:

1. Docker Compose can start the existing services locally.
2. The mock implementation is replaced by the interface-based pipeline.
3. A seeded synthetic fixture demonstrates patient-filtered retrieval end to end.
4. No test can retrieve evidence belonging to a different patient.
5. Every answered response includes resolvable provenance fields.
6. Missing evidence does not produce a fabricated answer.
7. Unit, integration, and API tests pass.
8. The README explains how to run the demo and its limitations.
9. A reviewed pull request, rather than a direct `master` push, is used for integration.

## 12. Evaluation Plan

After Eric's first Coherent ingestion is available, evaluate 12-20 manually checked questions covering demographics, conditions, medications, observations, dates, and longitudinal summaries. Record:

- source Recall@5 and Recall@10;
- patient-leakage count, which must remain zero;
- citation/provenance completeness;
- insufficient-evidence behavior;
- retrieval latency;
- common failures involving exact medical terms, dates, or structured values.

Hybrid retrieval is promoted from a later option only when these cases show a consistent failure that keyword retrieval can address. Self-RAG is considered only after retrieval and verification failures are measured separately.

## 13. Cloud Design (Documentation Only)

A future GCP deployment can map the local components as follows:

| Local component | Possible GCP service |
| --- | --- |
| FastAPI RAG container | Cloud Run initially; GKE if workflow/network needs require it |
| PostgreSQL/pgvector | Cloud SQL for PostgreSQL with supported vector extension |
| HAPI FHIR container | Cloud Run or GKE, connected to its own Cloud SQL database |
| Container images | Artifact Registry |
| Secrets | Secret Manager |
| Logs and metrics | Cloud Logging and Cloud Monitoring |
| Internal connectivity | Private networking and least-privilege service identities |

No GCP resource, credential, CI/CD deployment, or production data path is created in v0. Before a cloud implementation, the team must resolve healthcare-data governance, identity and access management, encryption, audit logging, regional storage, backups, and whether each chosen service is permitted for the intended data classification.

## 14. Planned Delivery Sequence

1. Commit this design for team review.
2. Add domain models, interfaces, and unit tests.
3. Add the patient-scoped pgvector adapter and integration fixture.
4. Replace the mock API path and add API tests.
5. Document the local demo and cloud mapping.
6. Integrate Eric's actual ingestion schema through the agreed adapter/view.
7. Run the evaluation set and decide whether hybrid retrieval is justified.

This sequence keeps the RAG work independently testable while making the final integration point with Eric explicit.
