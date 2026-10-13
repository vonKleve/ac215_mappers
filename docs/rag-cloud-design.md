# MAP RAG Cloud Design (Documentation Only)

## Purpose and boundary

This document maps the locally tested MAP v0 RAG system to Google Cloud. It is
an implementation direction, not a deployment record: this branch creates no
cloud project, network, database, service, secret, image repository, or IAM
binding.

The v0 behavior remains unchanged in a future deployment: authorize a patient
before retrieval, query only that patient's indexed evidence, fail closed when
the query/index embedding signatures differ, and return evidence-bound output.

## Suggested service mapping

| Local component | Suggested GCP service | Responsibility |
| --- | --- | --- |
| `rag-app` FastAPI container | Cloud Run | Stateless RAG API and domain orchestration |
| PostgreSQL 18 + pgvector | Cloud SQL for PostgreSQL with `vector` extension | RAG chunks, embeddings, and index metadata |
| HAPI FHIR container | A separately managed Cloud Run or GKE service backed by its own database | FHIR resource API; size and persistence requirements should determine the runtime |
| Local Docker images | Artifact Registry | Versioned application and HAPI images |
| Local environment values | Secret Manager plus non-secret service configuration | Database credentials and other sensitive configuration |
| Container logs | Cloud Logging | Request, retrieval, denial, and failure telemetry without record text |
| Service metrics and alerts | Cloud Monitoring | Latency, error-rate, saturation, and availability signals |
| Compose network | VPC/private connectivity | Private service-to-database traffic and restricted egress |

Cloud SQL supports PostgreSQL extensions including pgvector; enable and pin a
supported database/extension combination rather than assuming the local image's
version. See the official [supported extensions](https://cloud.google.com/sql/docs/postgres/extensions)
and [vector embedding guidance](https://cloud.google.com/sql/docs/postgres/generate-manage-vector-embeddings).

## Request and data flow

1. An authenticated caller reaches the RAG API over HTTPS.
2. An authorization adapter derives `AccessScope` from verified identity,
   role, purpose, consent, and patient relationship. The local
   `DEMO_ALLOWED_PATIENT_IDS` mechanism must not be used in production.
3. `RAGEngine` rejects an unauthorized patient before querying metadata,
   computing the embedding, or opening the evidence search path.
4. The API loads the stored index signature from Cloud SQL and compares the
   model ID, revision, vector dimension, normalization, and distance metric.
5. Cloud SQL executes a parameterized pgvector query that repeats both the
   requested-patient and allowed-patient predicates.
6. The API builds bounded context and returns an extractive draft with evidence
   IDs and FHIR-oriented provenance.
7. Logs record operational identifiers and outcomes, but not prompt text,
   clinical chunk text, embeddings, credentials, or tokens.

## Data and service separation

- Keep the HAPI transactional database and the RAG retrieval schema logically
  separate, even if an early non-production environment shares one Cloud SQL
  instance. Use different databases, users, and least-privilege grants.
- Eric's ingestion job is the only writer to the RAG index contract. The RAG
  service receives read-only access to `rag_chunks` and `rag_index_metadata`.
- Run ingestion as an explicit batch job or controlled service identity. Do not
  make indexing an implicit side effect of a user query.
- Store only the minimum text and provenance required for retrieval. DICOM and
  genomic source objects require a separate approved design; v0 does not copy
  or interpret them.
- Use immutable dataset and index versions so a new index can be validated
  before traffic moves to it.

## IAM, secrets, and privacy controls

- Give each runtime and ingestion job a separate service account with only the
  database, image, logging, and secret permissions it needs.
- Keep secrets out of images, Git, logs, and ordinary environment files. Follow
  Secret Manager's [least-privilege and version-pinning guidance](https://cloud.google.com/secret-manager/docs/best-practices).
- Prefer private database connectivity. Limit public ingress to the intended
  API front door and restrict outbound network access.
- Encrypt traffic in transit and use the platform's encryption at rest; add
  customer-managed keys only when project policy requires them.
- Log access denials, index-version mismatches, retrieval counts, and stable
  correlation IDs. Do not log protected record content.
- Define retention, deletion, backup, recovery, and audit-review procedures
  before using anything beyond approved synthetic data.
- Treat HIPAA eligibility and regulatory compliance as a project-level review,
  not a property conferred by choosing a particular cloud service.

## Images and delivery

Build the tested Dockerfile in CI, tag it with an immutable commit identifier,
scan it, and publish it to [Artifact Registry](https://cloud.google.com/artifact-registry/docs/docker).
Deploy Cloud Run by image digest. Promote the same digest through environments
after tests rather than rebuilding it per environment.

The delivery pipeline should run unit, API, PostgreSQL integration, and
end-to-end tests before publishing. Schema changes should be forward-compatible
and applied as a controlled migration before the new API revision receives
traffic.

## Production gaps to close

The following work is required before a real deployment:

1. Replace demo scope configuration with authenticated, audited authorization.
2. Select an approved embedding model and rebuild ingestion/query embeddings
   together under a new immutable index version.
3. Integrate Eric's Coherent/Synthea ingestion through the retrieval contract
   and validate provenance against actual HAPI resource identifiers.
4. Add rate limits, request-size controls, timeouts, retry policy, database
   pooling, and service-level monitoring.
5. Threat-model prompt injection, cross-patient leakage, malicious source text,
   and operational access.
6. Add a separate veracity-checker integration without allowing it to weaken
   the RAG layer's patient filter or evidence requirements.
7. Perform load, failure-recovery, privacy, and clinical-safety evaluations.

Until those gaps are closed, the system is a synthetic-data course prototype,
not a clinical system.
