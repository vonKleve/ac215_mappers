# MAP on Google Cloud

Medical Assistant Project (MAP) deployment to the cloud.


MAP deploys to Google Cloud Platform (GCP) using `pulumi`. 
The following components are deployed:

| Component | Cloud | Description |
| --- | --- | --- |
| `app` | Cloud Run | Main application served by Fast API |
| `ingestion` | Cloud Run | Data ingestion job launched manually |
| HAPI FHIR | Compute Engine VM |  Pre-built FHIR application for CRUD operations on structured medical data |
| Database | Cloud SQL for PostgreSQL | Holds `hapi_db` for HAPI, and `ehr_db_bge`, the record index (bge-base embeddings). `ehr_db` keeps the earlier MiniLM index |
| Language model | Vertex AI | Gemini 3.1 Flash-Lite, served by Google; `app` calls it as its service account |
| Evaluation pipeline | Vertex AI Pipelines | Tier 1 search evaluation, started by hand: runs `ingestion`, scores the search through `app`, logs to W&B ([evaluation-pipeline.md](evaluation-pipeline.md)) |
| Supporting services | Secret Manager | Holds credentials, encryption keys |
| Supporting services | Artifact Registry | Holds docker images which are deployed in Cloud Run or Compute Engine VM |
| Supporting services | Cloud Storage | Buckets storage - data bundles, the pipeline's outputs, the feature flags file, `pulumi` state |
| Supporting services | Cloud Logging | Collecting logs |
| Supporting services | Cloud Trace | Collecting traces |


## The deployed search: bge-base, 20 results

Since 2026-11-21 the cloud runs the best setup of our Tier 2 evaluation, 85.8% correct on the test
set ([Tier 2 test results](evaluation-tier2-test.md)). `app` and `ingestion` embed with
`BAAI/bge-base-en-v1.5` (768 dimensions), and each record search gives the agent the patient's 20
closest chunks. The index has its own database, `ehr_db_bge`, because a pgvector column holds one
vector size; `ehr_db` keeps the earlier MiniLM index.

The check, through the local proxy ([cloud runbook, step 6](../runbooks/cloud.md#6-check-that-it-works)):
one search as an admin, then one question as the demo patient Rosario Ortiz.

```text
POST /api/v1/rag/search  {"prompt": "cholesterol", "top_k": 20}
{"model": "BAAI/bge-base-en-v1.5", "found": 20}

POST /api/v1/me/ask  "What is my latest LDL cholesterol?"
HTTP/1.1 200 OK
X-Trace-Id: 1319efc010e53e29b65d627dbac9f1bc
{"response": "Your latest LDL cholesterol measurement is **107.44 mg/dL**, recorded on June 17, 2026
[Observation/bff9d9d5-ee3d-d852-da69-b0e349a3d2bc]. ... an active diagnosis of hyperlipidemia
[Condition/bff9d9d5-ee3d-d852-1658-18e02f5cbade] ..."}
```

The answer is correct: it is the newest of Rosario's 7 LDL readings in her raw FHIR record, and both
citations are her records. The question's trace in Cloud Trace: Gemini on Vertex AI asks for the
record search, which reads the index metadata, embeds the question (29 ms), runs the vector search
(6 ms) and builds the context; a second Gemini call writes the answer. 2.9 s in all.

![Cloud Trace of one question: agent, Gemini calls and the record search](images/cloud-trace-me-ask.png)

## Architecture

![Cloud architecture](diagrams/cloud-architecture.png)

Anyone can reach `app`'s URL, but Cloud Run lets through only callers with `roles/run.invoker`.
The React frontend isn't deployed: a caller uses curl, or runs the frontend's dev server on a laptop
through `gcloud run services proxy` ([cloud runbook, step 7](../runbooks/cloud.md#7-optional-run-the-frontend-against-the-cloud)).
Deploying it needs its nginx to add a Google identity token to the calls it forwards to `app`. The evaluation pipeline calls `app` too, as `map-pipeline`. Each workload
reaches the shared services in the bottom box with its own service account.

## Request flow

![Cloud request flow](diagrams/cloud-request-flow.png)

The caller logs in once, then sends each question with two tokens.

1. **Get an identity token.** The caller runs `gcloud auth print-identity-token`. The token is
   valid for 1 hour.
2. **Log in.** The caller sends `POST /api/v1/auth/login` with a patient ID and password.
   - Cloud Run's front end checks the identity token and the invoker role.
   - `app` checks the password: the patient's own hash in Cloud SQL, or `demo-patient-password`.
   - `app` reads `Patient/<id>` from HAPI.
3. **Get a session token.** `app` returns a session JWT for that patient, valid for 8 hours.
4. **Ask.** The caller sends `POST /api/v1/me/ask` with:
   - the identity token in `Authorization`
   - the session JWT in `X-MAP-Session`
   - the whole conversation in the body
5. **Check the session.** `app` checks the JWT's signature, expiry and claims, and takes the
   patient from `sub`. A body that names a patient gets a 422.
6. **Call Gemini.** The agent sends the question to Gemini on Vertex AI, which asks for one or
   both tools.
7. **Run the tools.**
   - `search_patient_records` embeds the question with bge-base inside the container, and takes
     this patient's 20 closest chunks from `ehr_db_bge`.
   - `query_patient_fhir` searches HAPI, with the patient filter set by `app`.
8. **Answer.** Gemini writes the answer from the tool results, citing records like
   `[Observation/1234]`, and `app` returns it.


## Security

### Cloud Security

Cloud Run instances are open to the internet, every call must contain Google identity token.
The caller needs `roles/run.invoker`, granted through the stack setting `appInvokers`, and a Google identity token in `Authorization`

HAPI VM and Cloud SQL are using private IPs only, reachable exclusively by the Cloud Run instances.

Cloud SQL databases are protected by user-password authentication, initially set up by `pulumi` and stored in Secret Manager. Cloud Run retrieves them when a container starts.


### Application Security

Cloud Run instances of the main application use JWT token to decide which patient the call is about.
It is passed in `X-MAP-Session` header and signed with HS256 using `session-secret`. It contains the following claims: `sub` (patient), `role` (admin/patient), `exp` (expiration), `iat`.
The login needs a password. The admin's is the secret `admin-password`. A patient created by sign-up has its own, kept as an Argon2id hash in the `patient_passwords` table of `ehr_db`. Every other patient uses the secret `demo-patient-password`. Pulumi sets both secrets from the stack settings `adminPassword` and `demoPatientPassword`, or generates them ([Cloud runbook, Passwords](../runbooks/cloud.md#passwords)). Only `app` reads both; the evaluation pipeline reads `admin-password`.

## Language model

Currently the agent uses Gemini 3.1 Flash-Lite (`gemini-3.1-flash-lite`) on Vertex AI, without
fine-tuning. Google serves the model, nothing is billed while nobody asks. The LLM endpoint target is easily replaceable with self-served GPU-based model.

The setting `LANGUAGE_MODEL` controls the target:

| Where | `LANGUAGE_MODEL` | Authentication |
|---|---|---|
| Cloud Run (`infra/env/app.yaml`) | `google-cloud:gemini-3.1-flash-lite`, with `GOOGLE_CLOUD_LOCATION=global` | the service account `map-app`, with `roles/aiplatform.user` |
| Compose (`backend/.env.local-docker`) | `google:gemini-3.1-flash-lite` | the Gemini API key in `../secrets/secrets.env` |

- **The location is `global`.** Vertex AI serves this model only there, `us-east1` and
  `us-central1` answer 404.
- **Vertex AI bills each call's tokens to the project.** One question can use about 200,000 input
  tokens ([observability in the cloud](observability-cloud.md)).
- **Other models.** `LANGUAGE_MODEL` takes any pydantic-ai
  provider. For example, `vllm:<model>` calls a
  self-hosted model at `VLLM_BASE_URL`, and a Gemini model tuned on Vertex AI is
  `google-cloud:projects/<number>/locations/<location>/endpoints/<id>`. Verified at startup.

## Feature flags

The bucket `ac215-map-app-config` holds `flags.json`, which switches `chat`, `signup` and `daily_question_limit` without a deploy. `app` gets its address in `FEATURE_FLAGS`. Each instance reads the file when a request needs a flag and its copy is older than 30 seconds, so no job polls it. `map-app` has only `roles/storage.objectViewer` on the bucket, so operators write the file with their own accounts. Object versioning keeps each version. [The cloud runbook](../runbooks/cloud.md#switch-features-live) has the commands.

## Deployment

`pulumi up` in `infra/` deploys everything: the infrastructure, the four images, and both Cloud
Run workloads.

1. **Preview.** `pulumi preview` lists the changes. It doesn't build the images, so an image that
   may have changed shows its digest as unknown.
2. **Apply.** `pulumi up` builds the `app`, `ingestion`, `hapi` and `evaluation` images for amd64, pushes them,
   and applies the changes. A failed build stops it before Cloud Run changes. Cloud Run runs each
   image by digest, so `app` gets a new revision only when its image changes.
3. **Load the data (by hand).** Upload the bundles to the bundles bucket, then run
   `gcloud run jobs execute ingestion --region us-east1 --wait`.

The [cloud runbook](../runbooks/cloud.md) has the full steps, from a new project to a running stack.

## Resources in the console

The links open the team's project `ac215-map` in `us-east1`. For another project, replace both in
the links. Pulumi adds a suffix to some names (shown as `-*`), so those links open the list.

| Resource | Name | Console |
|---|---|---|
| Cloud Run service | `app` | [revisions](https://console.cloud.google.com/run/detail/us-east1/app/revisions?project=ac215-map) |
| Cloud Run job | `ingestion` | [executions](https://console.cloud.google.com/run/jobs/details/us-east1/ingestion/executions?project=ac215-map) |
| Cloud SQL (PostgreSQL 18: `hapi_db`, `ehr_db_bge`, `ehr_db`) | `map-db-*` | [instances](https://console.cloud.google.com/sql/instances?project=ac215-map) |
| VM running HAPI | `hapi` | [VM instances](https://console.cloud.google.com/compute/instances?project=ac215-map) |
| VPC, subnet, Cloud SQL peering range | `map-vpc-*`, `map-subnet-*`, `map-psa-range-*` | [VPC networks](https://console.cloud.google.com/networking/networks/list?project=ac215-map) |
| Firewall rules | `allow-hapi-from-subnet-*`, `allow-ssh-from-iap-*` | [firewall](https://console.cloud.google.com/networking/firewalls/list?project=ac215-map) |
| Buckets | `ac215-map-data-bundles`, `ac215-map-pipeline-artifacts`, `ac215-map-patient-uploads`, `ac215-map-app-config` | [buckets](https://console.cloud.google.com/storage/browser?project=ac215-map) |
| Image registry | `map` (`app`, `ingestion`, `hapi`, `evaluation`) | [Artifact Registry](https://console.cloud.google.com/artifacts/docker/ac215-map/us-east1/map?project=ac215-map) |
| Secrets | `database-url`, `session-secret`, `hapi-db-password`, `wandb-api-key`, `admin-password`, `demo-patient-password` | [Secret Manager](https://console.cloud.google.com/security/secret-manager?project=ac215-map) |
| Pipeline runs | `map-eval-tier1-*` | [Vertex AI Pipelines](https://console.cloud.google.com/vertex-ai/pipelines/runs?project=ac215-map) |
| Service accounts | `map-app`, `map-ingestion`, `map-hapi-vm`, `map-pipeline` | [service accounts](https://console.cloud.google.com/iam-admin/serviceaccounts?project=ac215-map) |
| Project roles of the service accounts | — | [IAM](https://console.cloud.google.com/iam-admin/iam?project=ac215-map) |
| Enabled APIs | — | [APIs](https://console.cloud.google.com/apis/dashboard?project=ac215-map) |
| Pulumi state (made by hand) | `ac215-map-pulumi` | [bucket](https://console.cloud.google.com/storage/browser/ac215-map-pulumi?project=ac215-map) |
