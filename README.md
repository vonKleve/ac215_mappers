# Medical Assistant Project (MAP)

MAP is a course project. It answers questions about synthetic patient records.
Each answer uses only the records of one patient.
Each answer also shows the evidence that it comes from.

All patients come from [Synthea](https://synthea.mitre.org/), so no real people are in the data.

---

## Milestone 5 at a glance

**Try it:** https://34-8-135-31.sslip.io ([QR code](docs/images/qr-code.png)) ·
**Blog post:** [MAP: Medical Assistant Project](https://harvard-iacs.github.io/AC215-Projects/projects/ac215-fall-2026/map-medical-assistant/) ·
**Video:** [youtu.be/HemstlAAqts](https://youtu.be/HemstlAAqts)

In Milestone 5 we moved the served app from Cloud Run to Kubernetes on GKE Autopilot, and made both
new code and new data reach production the same way: a pull request, CI checks, an automatic deployment,
a check against the live site, and a rollback or a gate when something fails. Each row links its evidence:

| Deliverable | Where |
|---|---|
| Kubernetes: `app` and `frontend` run as Deployments on GKE Autopilot in `ac215-map`, `us-east1`, with a HorizontalPodAutoscaler on `app` (1 to 4 pods at 60% CPU), an Ingress behind a Google load balancer with a fixed IP and certificate, and `ingestion` as a CronJob. All of it is in the Pulumi program, next to the rest of the cloud | [MAP in the cloud](#map-in-the-cloud), [`infra/src/gke.py`](infra/src/gke.py), [`k8s_app.py`](infra/src/k8s_app.py), [`k8s_frontend.py`](infra/src/k8s_frontend.py), [`k8s_ingress.py`](infra/src/k8s_ingress.py), [`k8s_ingestion.py`](infra/src/k8s_ingestion.py), [#71](https://github.com/vonKleve/ac215_mappers/pull/71) |
| Scaling: `frontend` scaled by hand from 2 to 4 pods and back to 2 with `kubectl scale`; `app` scales itself with its autoscaler. The commands and their output | [Scaling](docs/milestone-5/scaling.md) |
| Continuous deployment: after CI passes on `master`, GitHub Actions runs `pulumi up`, then runs the read-only HTTP suite against the live site, and redeploys the last good commit if it fails. It signs in with Workload Identity Federation, so no key is stored in GitHub. On 2026-12-12 it caught a failing deployment and rolled it back | [`.github/workflows/cd.yml`](.github/workflows/cd.yml), [Continuous deployment](#continuous-deployment), [#72](https://github.com/vonKleve/ac215_mappers/pull/72), [#73](https://github.com/vonKleve/ac215_mappers/pull/73), [#88](https://github.com/vonKleve/ac215_mappers/pull/88) |
| ML workflow for data: a data pull request names a candidate dataset; after the merge, CD loads it next to the live one, scores it on the Cloud Run copy of `app`, and opens a pull request that promotes it only when every gate passes (thresholds below). A person approves the promotion by merging | [The data path](docs/milestone-5/data-path.md), [#82](https://github.com/vonKleve/ac215_mappers/pull/82), [#83](https://github.com/vonKleve/ac215_mappers/pull/83) |
| Continuous integration: each part (backend, evaluation, frontend, ingestion, infra) runs only when its files change; CI also runs the ingestion image itself, checks that Synthea still generates byte-identical patients, and checks DVC's remote and pointers. Pre-commit hooks run the same linters locally | [`.github/workflows/ci.yml`](.github/workflows/ci.yml), [#69](https://github.com/vonKleve/ac215_mappers/pull/69), [#75](https://github.com/vonKleve/ac215_mappers/pull/75), [#78](https://github.com/vonKleve/ac215_mappers/pull/78), [#79](https://github.com/vonKleve/ac215_mappers/pull/79), [#87](https://github.com/vonKleve/ac215_mappers/pull/87) |
| Tests: an HTTP API suite of 18 tests calls every route of a running stack (login, permissions, one patient's records only, citations that resolve, sign-up and uploads); its 14 read-only tests also run against production after each deployment. Backend line coverage is 90% in CI (gate: 70%); what is left untested is listed below | [#70](https://github.com/vonKleve/ac215_mappers/pull/70), [#74](https://github.com/vonKleve/ac215_mappers/pull/74), [testing.md](docs/milestone-4/testing.md) |
| The app: a citation in the chat opens its record in Records and highlights it; tables in answers render as tables; feature flags (such as sign-up) change within 30 seconds without a redeploy | [#77](https://github.com/vonKleve/ac215_mappers/pull/77), [#89](https://github.com/vonKleve/ac215_mappers/pull/89), [#86](https://github.com/vonKleve/ac215_mappers/pull/86), [feature flags](docs/runbooks/feature-flags.md) |
| Cost control: setting `paused` stops the HAPI VM and Cloud SQL, scales `app` and `frontend` to 0 pods and removes the load balancer; resuming brings back the same address | [Cloud runbook, pause and resume](docs/runbooks/cloud.md#pause-and-resume), [cleanup](docs/runbooks/cloud-cleanup.md) |

### ML workflow: metrics and thresholds

A candidate dataset is promoted only when the evaluation pipeline passes every gate. The pipeline
asks the questions against the Cloud Run copy of `app`, never the live site.

| Step | Metric | Passes at | Why this bar |
|---|---|---|---|
| Record search (Tier 1) | Recall@8 on the dev questions: the share of gold records among the first 8 search results | ≥ 0.70 | The first cloud run scored 0.751; 0.901 on 2026-12-03 |
| Answers (Tier 2) | Citation validity: the share of cited IDs that are real records of that patient | ≥ 0.95 | A margin under the dev score, 0.986 |
| Answers (Tier 2) | Groundedness, judged by Gemini: claims supported by the cited records | ≥ 0.90 | A margin under the dev score, 0.955 |
| Answers (Tier 2) | Behavior: says "not in your record" when it isn't, and sends advice questions to the care team | ≥ 0.80 | Dev score 1.0; held at 0.8 while one known miss is fixed (see [Known issues](#known-issues-and-limitations)), then back to 0.9 |

A metric that wasn't measured also fails the gate. Fact accuracy and gold recall are logged to W&B but
don't gate. Settings and defaults: [evaluation-pipeline.md](docs/milestone-4/evaluation-pipeline.md#tier-2-steps).

### What is not tested

Backend line coverage in CI is 90% (3,016 statements, 307 missed, run of 2026-12-12); the frontend's
is 80% of statements. The modules under 80%:

| Module | Coverage | Why |
|---|---|---|
| `cli/coherent_download.py` | 0% | A one-off script that downloaded an external dataset; not part of the app |
| `adapters/store/passwords_store.py` | 37% | Its SQL runs against the real Postgres in the System job and the HTTP suite, which don't count toward coverage |
| `adapters/store/uploads_store.py` | 45% | The same: exercised by the HTTP suite's sign-up and upload tests |
| `adapters/embeddings/fastembed_embedder.py`, `query_embedder.py` | 65%, 66% | Unit tests use a fake embedder; the real model download and load paths run only in the System job |
| `adapters/store/chunk_store.py` | 71% | Six tests run its SQL on a real Postgres; the rest runs in the System job |
| `adapters/files/upload_files.py` | 74% | The Cloud Storage branch is mocked; the local-folder branch is tested |
| `application/wiring.py` | 77% | Builds the real adapters from settings; each adapter is tested on its own |

### Milestone 5 documents

[`docs/milestone-5/`](docs/milestone-5/) holds what is new in Milestone 5:

| Document | What it covers |
|---|---|
| [data-path.md](docs/milestone-5/data-path.md) | From new data to a promoted index: the ML workflow, the chunk key, and the data checks in CI |
| [scaling.md](docs/milestone-5/scaling.md) | Scaling `frontend` by hand on GKE, with the commands and their output |

---

## Milestone 4 at a glance

In Milestone 4 we replaced the Streamlit chat with a React frontend, added login with passwords and
feature flags, and put the whole application under continuous integration: GitHub Actions lints,
tests and builds MAP on every pull request and on `master`, including end-to-end tests that drive the
real frontend in a browser. Each row links its evidence:

| Deliverable | Where |
|---|---|
| Application design: the user interface and its main flow, solution and technical architecture, data flow, a sequence diagram, the API contract summary, the code organization | [application-design.md](docs/milestone-4/application-design.md) |
| Frontend connected to the API, end to end: chat with typed-out answers and clickable citations, Records, sign-up, the admin's patient picker; loading, error and empty states | Screenshots in [the user flow](docs/milestone-4/application-design.md#the-primary-user-flow-today) |
| Containerized and run locally with one command: `docker compose up -d --build` starts Postgres, HAPI, the API at http://localhost:8000 and the frontend at http://localhost:8501 | [Local runbook](docs/runbooks/local.md), [Run MAP](#run-map) |
| API: every endpoint, with its request, response and errors; Swagger at http://localhost:8000/docs | [api.md](docs/milestone-4/api.md), [error-handling.md](docs/milestone-4/error-handling.md) |
| Continuous integration on GitHub Actions: Ruff, import layers, `tsc` and ESLint; unit, integration, system and end-to-end tests; the Docker builds | [Continuous integration](#continuous-integration), [`.github/workflows/ci.yml`](.github/workflows/ci.yml) |
| Automated tests: 652 Python tests (unit and integration), 31 frontend unit tests, 2 system tests against the running stack, 3 Playwright end-to-end tests, 24 infra tests | [testing.md](docs/milestone-4/testing.md) |
| Coverage in CI: 78% of the backend and evaluation code (80% for the backend alone), with CI failing under 70% | [testing.md, Coverage](docs/milestone-4/testing.md#coverage) |
| Test documentation: the tools, what each kind of test covers, how to run them locally | [testing.md](docs/milestone-4/testing.md), [Run the tests](#run-the-tests) |
| Answer quality in the cloud: Tier 2 joins the Vertex AI evaluation pipeline next to Tier 1. It asks the deployed `app` the EV-1 questions as each patient, judges the answers with Gemini on Vertex AI, logs the run to W&B, and fails when citation validity, groundedness or behavior is under its bar. The first run, on 2026-12-03 UTC, passed both tiers: Recall@8 0.901; citation validity 0.962, groundedness 0.901, behavior 1.0 | [Evaluation pipeline](docs/milestone-4/evaluation-pipeline.md), [Run the evaluation pipeline](docs/runbooks/cloud.md#run-the-evaluation-pipeline); W&B: [scores](docs/milestone-4/images/wandb-tier2-pipeline-summary.png), [the run on Vertex AI](docs/milestone-4/images/wandb-tier2-pipeline-overview.png), [config](docs/milestone-4/images/wandb-tier2-pipeline-config.png) |
| A new agent tool, chosen by evaluation: `find_condition_measurements` gives the tests usually used to track a condition the question names ("How is my diabetes doing?"), with the patient's readings. We also built a MedlinePlus tool for general explanations, and compared MAP with both tools off and on in a 24-question mini run of eval set v2 (147 questions in DVC, `dataset_v8`): on condition questions the answers stated more of the key facts (0.61 to 0.89) and their record claims were better supported (0.75 to 0.98); input tokens per answer halved. MedlinePlus sourced the general explanations (claims backed by a cited page: 0 to 0.83) but those answers left out the patient's own facts (explanation questions correct: 0.58 to 0.25), so it stays on its branch until that is fixed | [Eval set v2 and the mini run](https://github.com/vonKleve/ac215_mappers/blob/eval/eval2/evaluation/eval2/README.md), [chart](docs/milestone-4/images/eval2-mini-results.png); W&B: [the runs](docs/milestone-4/images/wandb-eval2-runs.png), [tools on: config and scores](docs/milestone-4/images/wandb-eval2-config.png), [baseline: config](docs/milestone-4/images/wandb-eval2-config-baseline.png) |
| Also new since Milestone 3: passwords, feature flags, and the frontend deployed to Cloud Run in front of the private API (both moved to GKE in Milestone 5) | [Cloud infrastructure, milestone 4](docs/milestone-4/cloud-infrastructure.md), [feature flags](docs/runbooks/feature-flags.md) |

---

## Milestone 3 at a glance

In Milestone 3 we deployed MAP to Google Cloud, added logs and traces, documented and tested the API,
compared embedding models on the search and on the answers (this model comparison is our
fine-tuning component, as agreed with our TA), and ran the search evaluation as a Vertex AI pipeline.
The best setup, bge-base embeddings with 20 search results, answers 85.8% of 194 test questions
correctly, and it is what the cloud runs. Each row links its evidence:

| Deliverable | Where |
|---|---|
| Cloud deployment: one `pulumi up` from `infra/` deploys the Cloud Run services `app` and `frontend`, the Cloud Run job `ingestion`, Cloud SQL (PostgreSQL with pgvector) and a VM for HAPI, in project `ac215-map`, `us-east1` | [Cloud runbook](docs/runbooks/cloud.md), cloud architecture: [milestone 4](docs/milestone-4/cloud-infrastructure.md), [milestone 3](docs/milestone-3/cloud-infrastructure.md) |
| The best model in the cloud: `app` embeds with bge-base and gives the agent 20 search results, the winner of the comparison below. Checked on 2026-11-21 with one search and one question | [The check and its output](docs/milestone-4/cloud-infrastructure.md#the-deployed-search-bge-base-20-results); screenshot: [Cloud Trace of the question](docs/milestone-4/images/cloud-trace-me-ask.png) |
| Access for the teaching staff: `app` accepts only callers with `roles/run.invoker`, which we grant with the stack setting `appInvokers` | [Cloud runbook, step 4](docs/runbooks/cloud.md#4-give-access) |
| Chat model on Vertex AI: Gemini 3.1 Flash-Lite at location `global`, called as the service account `map-app`, with no API key | [Language model](docs/milestone-3/cloud-infrastructure.md#language-model); screenshot: [the two Gemini calls of one question](docs/milestone-4/images/cloud-trace-me-ask.png) |
| Pause, resume, tear down and redeploy the stack with the settings `paused` and `protect` | [Cloud runbook](docs/runbooks/cloud.md#pause-and-resume) |
| Frontend in the cloud: the public `frontend` service serves the chat and calls the private `app` with its own identity, forwarding only the UI's routes | [How it works](docs/milestone-4/cloud-infrastructure.md#how-the-public-frontend-reaches-the-private-app), [Cloud runbook, step 7](docs/runbooks/cloud.md#7-open-the-frontend) |
| Curl calls to the cloud `app` through the local proxy: log in as a demo patient, then ask a question; `app` answers with a cited record | Screenshots: [the proxy](docs/milestone-3/images/curl-cloud-setup-proxy.png), [login and question](docs/milestone-3/images/curl-cloud-via-local-proxy.png); [Cloud runbook, step 6](docs/runbooks/cloud.md#6-check-that-it-works) |
| Login and sessions: login with a patient ID and password, or the admin password, returns a signed session token, and the patient endpoints take the patient from it | [Call the API](#call-the-api) |
| Documented API, checked by contract tests | [api.md](docs/milestone-4/api.md), [curl examples](docs/runbooks/api.md), Swagger at `/docs` |
| Error handling: each failure gets one error class, a safe message and a trace ID | [error-handling.md](docs/milestone-4/error-handling.md) |
| Logs and traces: Cloud Logging and Cloud Trace in the cloud, Grafana locally. No signal holds question text, record text, answers or patient IDs | [In the cloud](docs/milestone-4/observability-cloud.md), [locally](docs/milestone-3/observability-local.md); screenshot: [one question in Cloud Trace](docs/milestone-4/images/cloud-trace-me-ask.png) |
| Tests: 396 (299 unit, 97 integration), plus 9 tests of the Pulumi program; all pass (2026-11-21) | [testing.md](docs/milestone-4/testing.md), [Run the tests](#run-the-tests) |
| Model comparison on the search (Tier 1): five embedding models score the record search with code only. bge-base finds the most: Recall@8 +0.11 over MiniLM, on 200 patients of the synthetic set | [Tier 1 results](docs/milestone-3/evaluation-tier1.md), [evaluation/](evaluation/README.md); charts: [recall by K](docs/milestone-3/images/tier1-recall-by-k.png), [gain over MiniLM](docs/milestone-3/images/tier1-gain-vs-minilm.png) |
| Model comparison on the answers (Tier 2): code checks and an LLM judge, tracked in W&B. On the 194 test questions, correct after review: MiniLM 74.2%, bge-base 77.1%, bge-base with 20 search results 85.8%. Before that, the 50 hand-made EV-1 questions on dev | [Tier 2 test results](docs/milestone-4/evaluation-tier2-test.md); W&B: [summary](docs/milestone-4/images/wandb-tier2-test-summary.png), [correct answers](docs/milestone-4/images/wandb-tier2-test-correct.png), [config](docs/milestone-4/images/wandb-tier2-test-config.png), [answers](docs/milestone-4/images/wandb-tier2-test-answers.png). [EV-1 results](docs/milestone-3/evaluation-tier2.md); W&B: [summary](docs/milestone-3/images/wandb-tier2-summary.png), [config](docs/milestone-3/images/wandb-tier2-config.png), [answers](docs/milestone-3/images/wandb-tier2-answers.png) |
| Workflow on Vertex AI Pipelines: 4 steps run the `ingestion` job, keep the Tier 1 questions of the patients `app` serves, score the record search and log it to W&B, and fail the run when Recall@8 on dev is under 0.7. The first run scored 0.751 | [Evaluation pipeline](docs/milestone-4/evaluation-pipeline.md), [Cloud runbook](docs/runbooks/cloud.md#run-the-evaluation-pipeline) |
| Data: `dataset_v4` to `dataset_v6` add 1,000 living Boston patients and 1,943 synthetic question-answer pairs | [Data versioning](#data-versioning), [Synthetic patients](docs/milestone-3/synthetic-patients.md), [Synthetic questions](docs/milestone-3/synthetic-questions.md) |

![Cloud architecture](docs/milestone-4/diagrams/cloud-architecture.png)

### Milestone 3 documents

Every Milestone 3 document is in [`docs/milestone-3/`](docs/milestone-3/):

| Document | What it covers |
|---|---|
| [cloud-infrastructure.md](docs/milestone-3/cloud-infrastructure.md) | The cloud as handed in: the deployed components, the architecture, the request flow, security, the language model, and links to each resource in the console |
| [api.md](docs/milestone-3/api.md) | Every endpoint, with its request, response and errors |
| [error-handling.md](docs/milestone-3/error-handling.md) | The error classes, what the caller sees, and the trace ID |
| [observability-cloud.md](docs/milestone-3/observability-cloud.md), [observability-local.md](docs/milestone-3/observability-local.md) | Logs and traces, in the cloud and locally |
| [testing.md](docs/milestone-3/testing.md) | The unit, integration and infra tests, and how to run them |
| [synthetic-patients.md](docs/milestone-3/synthetic-patients.md) | The synthetic Boston patients: how the 1,000-patient dataset was generated and checked, and how close it is to Boston |
| [synthetic-questions.md](docs/milestone-3/synthetic-questions.md) | The synthetic question set: how 1,943 patient questions with cited answers were generated and checked |
| [evaluation-tier1.md](docs/milestone-3/evaluation-tier1.md) | Tier 1: how well the record search finds the gold records, and the embedding models compared |
| [evaluation-tier2.md](docs/milestone-3/evaluation-tier2.md) | Tier 2: answer quality, with code checks and an LLM judge |
| [evaluation-tier2-test.md](docs/milestone-3/evaluation-tier2-test.md) | Tier 2 on the test set: MiniLM vs bge, and 20 search results instead of 8 |
| [evaluation-pipeline.md](docs/milestone-3/evaluation-pipeline.md) | The Tier 1 evaluation pipeline on Vertex AI |
| [images/](docs/milestone-3/images/) | Screenshots: curl calls to the cloud `app` through the local proxy, Cloud Trace, W&B runs, Tier 1 charts |
| [diagrams/](docs/milestone-3/diagrams/) | The architecture and request-flow diagrams, with their sources |

### Milestone 4 documents

[`docs/milestone-4/`](docs/milestone-4/) holds what changed after Milestone 3 was handed in. Each document that also exists in `docs/milestone-3/` links to its handed-in version.

| Document | What it covers |
|---|---|
| [application-design.md](docs/milestone-4/application-design.md) | The application design: the user interface and its main flow, the solution and technical architecture, data flow, a sequence diagram, the API contract summary and the code organization |
| [cloud-infrastructure.md](docs/milestone-4/cloud-infrastructure.md) | What changed in the cloud since Milestone 3, and how the public `frontend` reaches the private `app` |
| [api.md](docs/milestone-4/api.md) | Every endpoint, with passwords, sign-up, uploads and feature flags |
| [error-handling.md](docs/milestone-4/error-handling.md) | The error classes, with `login_failed`, `feature_paused` and `daily_limit` |
| [observability-cloud.md](docs/milestone-4/observability-cloud.md) | Logs and traces in the cloud, with one question to the deployed `app` in Cloud Trace |
| [testing.md](docs/milestone-4/testing.md) | The tests, as of 2026-11-21 |
| [evaluation-tier2-test.md](docs/milestone-4/evaluation-tier2-test.md) | Tier 2 on the test set, after a second pass |
| [evaluation-pipeline.md](docs/milestone-4/evaluation-pipeline.md) | The evaluation pipeline, which now logs in as the admin |
| [images/](docs/milestone-4/images/), [diagrams/](docs/milestone-4/diagrams/) | Screenshots, and the architecture and frontend request-flow diagrams with their sources |

---

## Milestone 2 at a glance

| Deliverable | Where |
|---|---|
| Environment setup and run | [Local runbook](docs/runbooks/local.md) |
| Dockerfiles | `backend/Dockerfile`, `frontend/Dockerfile`, `synthea/Dockerfile.generator`, `data-versioning/Dockerfile` |
| Data versioning | DVC, tags `dataset_v1` to `dataset_v3`: [Data versioning](#data-versioning) |
| RAG pipeline: collection, chunking, vector database | [Ingestion](backend/src/ingestion/README.md), [data guide](docs/DATA.md) |
| One retrieval, input and output | [Using the app](#using-the-app) |
| Logs from a pipeline run | [docs/evidence/seed-job.log](docs/evidence/seed-job.log) |
| App skeleton | Chat (Streamlit then, React now) and FastAPI agent: [Using the app](#using-the-app) |
| Architecture | [How it fits together](#how-it-fits-together), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Tests | [Run the tests](#run-the-tests) |

![Running containers](docs/images/containers.png)

---

## Run MAP

Clone the repo, then follow one of the two runbooks. They have the full steps, and they are the
reference for running and deploying MAP.

```bash
git clone https://github.com/vonKleve/ac215_mappers.git
cd ac215_mappers
```

| Where | Runbook | What it covers |
|---|---|---|
| A laptop, with Docker Compose | [docs/runbooks/local.md](docs/runbooks/local.md) | Start the stack, load the 5 demo patients, open the chat, start the trace viewer |
| Google Cloud | [docs/runbooks/cloud.md](docs/runbooks/cloud.md) | Deploy with one `pulumi up`, give access, load the data, check `app` with curl, open the frontend, redeploy, pause, tear down |
| Cleaning up, on a laptop | [docs/runbooks/local-cleanup.md](docs/runbooks/local-cleanup.md) | Stop the stack, delete the local data, images, caches and generated files, sign out |
| Cleaning up, on Google Cloud | [docs/runbooks/cloud-cleanup.md](docs/runbooks/cloud-cleanup.md) | Pause, remove the Kubernetes setup, tear down, delete the project, and what Pulumi doesn't manage |

Locally, `app` calls the Gemini API with a key in `../secrets/secrets.env`.
In the cloud, it calls Vertex AI as its service account, so it needs no key.

### MAP in the cloud

The chat runs at **https://34-8-135-31.sslip.io** ([QR code](docs/images/qr-code.png)), on GKE Autopilot in
project `ac215-map`. Log in as in [step 7 of the cloud runbook](docs/runbooks/cloud.md#7-open-the-frontend).
To look inside the cluster:

```bash
gcloud container clusters get-credentials map --region us-east1 --project ac215-map
kubectl -n map get deploy,hpa,ingress      # app 1/1, frontend 2/2, the load balancer's IP
kubectl -n map logs deploy/app --tail 20   # app's latest JSON log lines
kubectl -n map create job ingestion-$(date +%s) --from=cronjob/ingestion   # load new data
```

### The demo patients

The seed jobs prepare the demo data:

1. `synthea-generator` generates the 20 patients of the `synthea-boston-v2` dataset.
2. `ingestion` loads 5 of them, the demo set `synthea-boston-v2-demo`.
   Their records go into HAPI, and their chunks and embeddings go into the search index.

In the cloud, the `ingestion` job loads the same 5 patients.

**Why generate 20 patients but load only 5?**
Generating 20 shows the generation step and gives a range of test cases; loading 5 keeps the demo
fast (2,635 chunks to embed instead of 15,035). The 5 cover different cases: a lab trend, several
chronic conditions, a child, a thin record, and a lung condition. To try others, change the patient
IDs in `compose.yaml`, or [load all 20](#load-other-data).

### Using the app

* **Chat:** http://localhost:8501. Log in as a patient with a patient ID from the table below and
  the demo patients' password, or as an admin with the admin password. Both passwords are in
  `backend/.env.local-docker` (`DEMO_PATIENT_PASSWORD` and `ADMIN_PASSWORD`). An admin can then pick any
  patient from the list in the sidebar.
  **Create a patient** on the login page makes a new, empty patient with a password you choose
  (15 to 128 characters) and logs you in as it. Save the patient ID: you need it and the password to log in again.
  The patients appear once they are loaded into HAPI; refresh the page if it shows an error.
  After login, **Chat** answers questions and **Records** lists the patient's records by type, newest first.
  A citation in an answer, such as `[Observation/123]`, opens **Records** on that record: it loads more pages
  until the record is in the list, then scrolls to it and marks it.
  Reloading the page logs you out, because the session token is kept in memory only.
  In the cloud, the chat is at https://34-8-135-31.sslip.io: see [MAP in the cloud](#map-in-the-cloud).
* **API docs (Swagger):** http://localhost:8000/docs
* **HAPI, the raw records:** http://localhost:8080/fhir/swagger-ui/

| Patient | Patient ID | Try asking |
|---|---|---|
| Rosario Ortiz | `bff9d9d5-ee3d-d852-9c67-36d8361a4a4a` | How has my LDL cholesterol changed? |
| Corie Greenholt | `ba419d35-0dfe-8af7-347c-eebf02485a56` | What are my active conditions? |
| Antonia Garibay | `aee7bbe1-0c45-c028-1e62-1f4cdb30c273` | Do I have any cholesterol results? |
| Herschel Greenfelder | `c86c400e-ff88-a1e3-2e23-caa4d8311f47` | Summarize my health. |
| Karina Runolfsson | `35b353dd-402b-571a-d67a-af0a104d0854` | What is emphysema, and how is mine being treated? |

![The chat answers with citations](docs/images/chat-ui.png)

**One retrieval, step by step.** The chat's answers come from a search over the patient's records.
To see that search on its own, without the LLM, use Swagger. The search accepts any patient, so it
needs an admin session:

1. Choose `POST /api/v1/auth/login`, click **Try it out**, and send
   `{"role": "admin", "password": "<ADMIN_PASSWORD>", "patient_id": "bff9d9d5-ee3d-d852-9c67-36d8361a4a4a"}`.
   Copy the `token`.
2. Click **Authorize** at the top of the page and paste the token.
3. Choose `POST /api/v1/rag/query`, click **Try it out**, and send:

```json
{"prompt": "What conditions does the patient have?", "patient_id": "bff9d9d5-ee3d-d852-9c67-36d8361a4a4a", "top_k": 3}
```

The response lists the best-matching pieces of Rosario Ortiz's record.
Each one names the FHIR record it comes from (`source_reference`, e.g. `Condition/...`),
which opens in HAPI at `http://localhost:8080/fhir/<source_reference>`.

![One retrieval in Swagger](docs/images/retrieval-swagger.png)

### Call the API

Every call after login sends the session token in the `X-MAP-Session` header.
The patient comes from the token, so the patient endpoints take no patient ID.

| Endpoint | Session | What it does |
|---|---|---|
| `GET /api/v1/auth/patients` | admin | Every patient in HAPI, for the admin's patient list |
| `POST /api/v1/auth/login` | none | `{"role", "password", "patient_id"}` returns a session token, valid for 8 hours. `patient_id` is required for a patient and optional for the admin |
| `POST /api/v1/auth/switch` | admin | `{"patient_id"}` returns a session for that patient, with the same expiry |
| `GET /api/v1/me/records` | patient or admin | The record types one can browse |
| `GET /api/v1/me/records/{type}?offset=0` | patient or admin | 50 records of one type, newest first |
| `POST /api/v1/me/ask` | patient or admin | Ask the assistant; the body is `{"messages": [...]}`, the whole chat |
| `POST /api/v1/rag/query`, `POST /api/v1/rag/search` | admin | Search the index for any patient, without the LLM |
| `GET /health` | none | 200 while the app runs |

Every response except `/health` has an `X-Trace-ID` header.
A classified failure returns `{detail, error_class, trace_id}` ([error handling](docs/milestone-4/error-handling.md)).
[api.md](docs/milestone-4/api.md) is the full contract, and `test_api_contract.py` checks the app against it.
On Cloud Run, each call also needs a Google identity token; `gcloud run services proxy` adds it.
[docs/runbooks/api.md](docs/runbooks/api.md) has calls for both the local stack and Cloud Run.

On the local stack, log in, then browse and ask (needs `jq`):

```bash
TOKEN=$(curl -s -X POST localhost:8000/api/v1/auth/login -H 'content-type: application/json' \
  -d '{"role": "patient", "patient_id": "bff9d9d5-ee3d-d852-9c67-36d8361a4a4a", "password": "<DEMO_PATIENT_PASSWORD>"}' | jq -r .token)
curl -s -H "X-MAP-Session: $TOKEN" localhost:8000/api/v1/me/records/Condition
curl -s -X POST localhost:8000/api/v1/me/ask -H "X-MAP-Session: $TOKEN" -H 'content-type: application/json' \
  -d '{"messages": [{"role": "user", "content": "What was my last LDL result?"}]}'
```

---

## How it fits together

![System architecture](docs/diagrams/system-architecture.png)

The diagram shows the local stack. In the cloud, `app` and `frontend` run on GKE Autopilot behind an
HTTPS load balancer, PostgreSQL runs on Cloud SQL, and HAPI runs on a VM. Cloud Run keeps a copy of
`app` and the `ingestion` job for the evaluation pipeline ([infra/README.md](infra/README.md) lists every part).

* **Backend:** FastAPI on Python 3.14, managed with [`uv`](https://astral.sh/uv).
* **Agent:** `pydantic-ai`, with three tools. `search_patient_records` searches the record index,
  and `query_patient_fhir` queries HAPI. `find_condition_measurements` takes a condition the question
  names ("How is my diabetes doing?") and returns the tests usually used to track it, with the
  patient's readings. All three are limited to the patient of the session.
  `CONDITION_MEASUREMENTS_TOOL=off` turns the third one off.
* **Frontend:** React 19 and TypeScript, built with Vite and served by nginx. nginx also forwards
  `/api/` to `app`, so the browser talks to one origin and the backend needs no CORS. In the cloud it
  runs in the cluster behind the load balancer, and only its pods may call the Service `app`.
* **Patient records:** HAPI FHIR server (HL7 FHIR R4).
* **Search index:** PostgreSQL 18 with `pgvector`.
* **Embedding model:** through fastembed, inside the container: `BAAI/bge-base-en-v1.5` (the better one in our evaluation) in the cloud; locally `all-MiniLM-L6-v2` by default, or bge-base with `compose.bge.yaml`. The `app` and `ingestion` images include both.
* **Chat model:** Gemini 3.1 Flash-Lite. Locally through the Gemini API with a key, in the cloud through Vertex AI.
  `LANGUAGE_MODEL` takes any pydantic-ai `provider:model`.
* **Logs and traces:** JSON logs on stdout and OpenTelemetry traces. Locally, `compose.observability.yaml`
  adds Grafana to view both. In the cloud, they go to Cloud Logging and Cloud Trace.
* **Containers:** Docker and Docker Compose.
* **Cloud:** Google Cloud, deployed with a Pulumi program in Python (`infra/`).
* **Evaluation:** `evaluation/`, its own uv project, tracked in Weights & Biases.

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains the diagram, the data pipeline, and the request flow.

Not built yet: a citation gate that checks every cited record,
Health Math tools for trends and calculations, and an LLM veracity checker.

---

## Directory structure

```text
ac215_mappers/
├── backend/
│   ├── Dockerfile         # Two images: "app" (the API) and "ingestion" (the data job)
│   ├── pyproject.toml     # Backend dependencies (uv), with "api" and "ingestion" groups
│   ├── src/               # The backend code. See "Backend layers" below.
│   └── tests/             # Unit and integration tests
├── frontend/              # React chat (Vite, TypeScript), its nginx config and Dockerfile
├── evaluation/            # Tier 1 and Tier 2 evaluation, question sets, W&B tracking
├── e2e/                   # Playwright end-to-end tests of the main user flows (README.md: how to run)
├── infra/                 # Pulumi program for Google Cloud, the HAPI image, the Cloud Run environment
├── synthea/               # Generates the synthetic patients: Dockerfile.generator, generate.sh
├── data-versioning/       # The DVC container and how we version the data
├── scripts/               # Postgres setup: databases, users, and the ehr_db schema
├── docs/                  # Architecture, data guide, diagrams, screenshots, run logs
│   ├── milestone-3/       # Cloud, API, errors, observability, testing, evaluation, synthetic data
│   ├── milestone-4/       # What changed since Milestone 3: frontend in the cloud, API, errors
│   └── runbooks/          # How to run MAP locally and on Google Cloud
├── data/                  # Generated data (not in git); raw.dvc and synth-qa.dvc are the DVC pointers
├── compose.yaml           # Every container, the seed jobs, and the DVC tool
├── compose.observability.yaml  # The local trace viewer (Grafana)
├── compose.bge.yaml       # Run app and ingestion on bge-base, in its own database
├── compose.ci.yaml        # The stub language model and test fixtures, for the system tests
├── .github/workflows/     # CI: lint, test and build on every pull request and on master
├── pyproject.toml         # uv workspace (backend, evaluation) and pytest settings
└── uv.lock                # Exact versions of all dependencies

```

Dependencies per container: `app` and `ingestion` use `backend/pyproject.toml` (locked in `uv.lock`),
and `frontend` uses `frontend/package.json` (locked in `frontend/package-lock.json`).
`synthea-generator` runs a Java program, so it has no Python dependencies.
`dvc` pins DVC 3.67.1 in its Dockerfile.

## Backend layers

The backend uses Domain-Driven Design and hexagonal architecture.
The code in `backend/src` has five layers:

| Layer | Folders | What it does |
|---|---|---|
| Entrypoints | `api/`, `cli/` | They read the input and format the output. They call `application/`. |
| Application | `application/`, `agent/` | It holds the use cases and the settings. `application/wiring.py` builds all adapters. |
| Adapters | `adapters/` | They connect to the outside: Postgres, fastembed and HAPI. |
| Ingestion | `ingestion/` | It loads, chunks and indexes the records. |
| Domains | `domains/` | It holds the retrieval logic and the ports. |

### The rules

* A layer imports only the layers below it.
* Folders on the same layer don't import each other: `api/` and `cli/`, `application/` and `agent/`.
* A **port** is an interface (an ABC). It says what the code needs from the outside.
* Each port lives with the code that needs it.
  For example, `FhirClient` is in `ingestion/ports.py`.
* An **adapter** implements a port with one technology.
  For example, `HapiFhirClient` implements `FhirClient` over HTTP.
* Only `application/wiring.py` creates adapters.
* `api/` and `cli/` never import `adapters/` directly.

### How the rules are checked

import-linter checks them, with the contracts in `[tool.importlinter]` in `backend/pyproject.toml`.
The test `backend/tests/unit/test_architecture.py` runs it, so a wrong import fails the test suite.
By hand: `cd backend && uv run lint-imports`.

---


## Data versioning

The raw data in `data/raw` is versioned with [DVC](https://dvc.org).
Git holds only the pointer files `data/raw.dvc` and `data/synth-qa.dvc`.
The files are in the Google Cloud Storage bucket `gs://map-ac215-dvc/dvc_store`.
Each version is a Git tag.

| Tag | Contents | Files | Size |
|---|---|---|---|
| `dataset_v1` | Coherent: 171 patients (FHIR, DICOM, DNA) | 516 | 6.65 GB |
| `dataset_v2` | v1 + `synthea-boston-v1`: 109 Boston patients | 628 | 6.99 GB |
| `dataset_v3` | v2 + `synthea-boston-v2`: 20 patients, the source of the demo | 651 | 7.04 GB |
| `dataset_v4` | v3 + `synthea-boston-1k`: 1,000 living and 123 deceased Boston patients | 1,777 | 10.56 GB |
| `dataset_v5` | v4 + `synthea-boston-1k-mini` (60 patients), and `data/synth-qa`: 1,943 synthetic question-answer pairs | 1,840 + 10 | 10.62 GB + 14 MB |
| `dataset_v6` | v5 split by patient into test (100) and dev (900); the mini set cut to 50 dev patients | 1,830 + 10 | 10.61 GB + 14 MB |

[data-versioning/README.md](data-versioning/README.md) describes each version and how to pull one.
The synthetic question-answer pairs are for evaluation: [how they were made](docs/milestone-3/synthetic-questions.md), and [how to run the generator](evaluation/datasets/synth/REFERENCE.md).

Which data each container uses:

| Container | Data |
|---|---|
| `synthea-generator` | Writes `data/raw/synthea-boston-v2`, byte-identical to the copy in `dataset_v3` |
| `ingestion` | Reads `data/raw/synthea-boston-v2` and loads 5 patients as `synthea-boston-v2-demo` |
| `app` | Serves `synthea-boston-v2-demo` (`RAG_DATASET_ID` in `backend/.env.local-docker`; in the cloud, [`infra/env/datasets.yaml`](infra/env/datasets.yaml)) |
| `dvc` | Pushes and pulls `data/raw` |

You do not need DVC to run the demo: the seed job generates the same files.

![DVC status and diff](docs/images/dvc.png)

MIMIC-IV's license and use restrictions keep it out of DVC; using it would need another way to version it.

---

## Secrets and credentials

No key is in the repository or in an image.

Locally, keys live in `../secrets/`, next to the repository, outside the Docker build context.

| File | Used by | How the container gets it |
|---|---|---|
| `secrets.env` (`GEMINI_API_KEY`; `WANDB_API_KEY` and `ANTHROPIC_API_KEY` for evaluation) | `app`, the evaluation scripts | Compose loads it for `app` (`env_file`); the scripts read it with `uv run --env-file` |
| `data-service-account.json` (GCS key) | `dvc` | Mounted read-only at `/secrets`; `GOOGLE_APPLICATION_CREDENTIALS` points to it |

Each teammate has their own key for the same service account.

The other settings are in `backend/.env.local-docker`.
None of them has a default in the code, so the app and the ingestion job stop at start-up and name any variable that is missing.
Two of them are secrets: `SESSION_SECRET` signs session tokens, and `ADMIN_PASSWORD` and `DEMO_PATIENT_PASSWORD` are the login passwords (see [Known issues and limitations](#known-issues-and-limitations)). The values in that file are for local use only.

In the cloud, Pulumi generates the secrets `database-url`, `session-secret` and `hapi-db-password`
and stores them in Secret Manager, with the W&B key `wandb-api-key` for the evaluation pipeline. The secrets
`admin-password` and `demo-patient-password` come from the stack settings `adminPassword` and `demoPatientPassword`,
or are generated when a setting is unset ([Cloud runbook, Passwords](docs/runbooks/cloud.md#passwords)). Cloud Run passes `database-url` to `app` and `ingestion`,
and `session-secret`, `admin-password` and `demo-patient-password` to `app`. The HAPI VM reads `hapi-db-password` at boot.
`app` calls Vertex AI as its service account `map-app`, so the cloud has no Gemini API key.
The other cloud settings are in `infra/env/app.yaml` and `infra/env/ingestion.yaml`.

---

## Known issues and limitations

* **Synthetic data only, not a medical device.** Every patient comes from Synthea. MAP explains what is
  in the record; it does not diagnose or give treatment advice, and it is not HIPAA compliant.
* **Uploads are not identity-checked.** An upload can only change the signed-in patient's own record:
  a file that names another patient is refused, and every resource gets a new ID. But MAP doesn't check
  that the file really is that person's. A real deployment would pull records from the hospital with
  SMART on FHIR instead.
* **Lists stop short.** Answers that list a whole record, such as all active conditions or medicines,
  are incomplete about a third of the time, even with 20 search results
  ([Tier 2 test results](docs/milestone-4/evaluation-tier2-test.md)).
* **Past medicines from notes.** With 20 search results, MAP can report a medicine mentioned in an old
  clinical note as current (`antonia-meds`). This is why the behavior gate is 0.8 rather than 0.9.
* **The ML workflow's first cloud run is blocked by billing.** Since early December, Vertex AI refuses
  most of the pipeline's Gemini calls with "Access requires an eligible paid billing account", which
  fails the answer gates, so no candidate dataset can be promoted until the billing account is upgraded.
  The workflow is built and tested ([the data path](docs/milestone-5/data-path.md)).
* **One cloud environment.** The Cloud Run copy of `app` serves as staging for the ML workflow; there
  is no separate staging cluster.
* **The cluster always costs something.** Unlike Cloud Run, it keeps at least one pod of each service,
  so we added the `paused` setting. The address is an `sslip.io` name for the load balancer's IP, not
  a domain of our own.
* **Text only.** The search does not read images (DICOM) or genomic data.
* **Logins.** The admin has one password and can open any patient. A patient created by sign-up has
  its own password, stored as an Argon2id hash. Every other patient, such as the Synthea patients,
  shares `DEMO_PATIENT_PASSWORD`, which is acceptable only because every record is synthetic. There is
  no lockout or rate limit on failed logins and no password reset. Logging out forgets the token in the
  browser, but the token stays valid until it expires, 8 hours after login.
* **The MedlinePlus tool is not merged.** It sourced general explanations well but left out the
  patient's own facts, so it stays on its branch.

---

## Developer guide

This part is for the team: setting up a machine, loading other data, and everyday commands. You do not need any of it to run the demo.

### Set up once

* An editor. We use [Visual Studio Code](https://code.visualstudio.com/).
* [uv](https://astral.sh/uv), to run the code and the tests outside Docker.
  Run `uv sync` once. It installs the exact versions from `uv.lock`.
* For DVC: your GCS key at `../secrets/data-service-account.json`, then `docker compose build dvc`.
* For the cloud: gcloud and Pulumi, as listed in the [cloud runbook](docs/runbooks/cloud.md#prerequisites).

### Everyday commands

```bash
docker compose up -d --build app      # after a code change: the code is copied into the image
docker compose up -d --build -V       # after a dependency change (the -V matters)
docker compose logs -f app            # follow the API's logs
docker compose down                   # stop; the data is kept
docker compose down -v                # stop and delete all data (HAPI and the search index)
```

On Windows, use Git Bash, and add `-T` to `docker compose exec` and `docker compose run`.

### Load other data

The app serves one dataset at a time: `RAG_DATASET_ID` in `backend/.env.local-docker`.
To load another one, run ingestion on its folder, then point the app at it:

```bash
docker compose --profile seed run --rm --no-deps ingestion \
  python -m cli.ingest all --fhir-dir data/raw/<folder>/fhir --dataset <name>
# set RAG_DATASET_ID=<name> in backend/.env.local-docker, then:
docker compose up -d app
```

| Data | `<folder>` | `<name>` | Chunks to embed |
|---|---|---|---|
| All 20 Boston patients | `synthea-boston-v2` | `synthea-boston-v2` | 15,035 |
| 109 Boston patients | `synthea-boston-v1` | `synthea-boston-v1` | 91,739 |
| Coherent, 171 patients | `coherent` | `coherent-11-07-2022` | 255,264 (about 1.5 hours) |

* Get `synthea-boston-v1` and Coherent with DVC (below). The seed job only generates `synthea-boston-v2`.
* A load can be stopped and run again: it skips what is already loaded.
* After changing the chunker, re-embed a dataset with `--reset`. Another embedding model needs its own database ([Search index tables](#search-index-tables)).
* Datasets that share patients (`synthea-boston-v1` and `-v2` share seed 42; the 1k set shares its
  patients with its mini set) keep their own chunks: the search index keys chunks by dataset and FHIR ID.
* The MS3 evaluation data, `synthea-boston-1k` and its 50-patient mini set:
  [Getting the data](evaluation/datasets/synth/REFERENCE.md#getting-the-data).

### Data with DVC

DVC runs in its own container, so it does not need to be installed.

```bash
docker compose run --rm -T dvc dvc pull                             # all data for this version (~10.6 GB)
docker compose run --rm -T dvc dvc pull data/raw/synthea-boston-v1  # one folder only
docker compose run --rm -T dvc dvc status                           # does data/raw match the pointer?
```

To make a new data version, follow [data-versioning/README.md](data-versioning/README.md#making-a-new-version).
Always `dvc push` before `git push`.

### Git workflow

```bash
git switch master && git pull
git switch -c my-change                 # one branch per change
git add <files> && git commit -m "Say what changed"
git push -u origin my-change            # then open a pull request on GitHub
```

We squash-merge every pull request.
Data versions are Git tags: push the tag before merging.

### Ingestion commands

The ingestion job uses a command-line tool.
You can also run the tool in the running `app` container, which has its settings:

```bash
docker compose exec app python -m cli.ingest --help
docker compose exec app python -m cli.ingest stats   # what is in the search index
docker compose exec app python -m cli.ingest search "blood pressure" --patient Rosario
```

[backend/src/ingestion/README.md](backend/src/ingestion/README.md) describes every command and the chunk format.
[docs/DATA.md](docs/DATA.md) describes the data.

---

### Run the tests

The Python tests need no Docker and no network: the integration tests mock Postgres, HAPI, Gemini and
the embedding model. The frontend's unit tests run in jsdom. The system and end-to-end tests need
the stack: [e2e/README.md](e2e/README.md) has their commands.

```bash
uv run pytest -q                       # backend and evaluation: 652 tests
uv run ruff check . && (cd backend && uv run lint-imports)
(cd infra && uv run pytest -q)         # the Pulumi program, with every Google Cloud call mocked
(cd frontend && npm ci && npm run typecheck && npm run lint && npm test)
```

[docs/milestone-4/testing.md](docs/milestone-4/testing.md) describes the tools, what each kind of test
covers, and the coverage.

### Pre-commit hooks

[`.pre-commit-config.yaml`](.pre-commit-config.yaml) runs fast checks on the staged files before each commit, so
CI finds fewer problems: Ruff and the import layers (with the versions in `uv.lock`, as CI), YAML and TOML
syntax, merge conflict markers, private keys, files over 1 MB (data goes to DVC), trailing whitespace and the
final newline. Saved evaluation outputs, labeling sheets and test fixtures are left as they are. Set it up
once, from the repo root:

```bash
uvx pre-commit install           # every `git commit` now runs the hooks
uvx pre-commit run --all-files   # run them on the whole repo
```

The frontend's checks (`tsc`, ESLint) need Node, so they stay in `npm run lint` and CI.

### Continuous integration

GitHub Actions runs [`.github/workflows/ci.yml`](.github/workflows/ci.yml) on every pull request and on
every push to `master`; the Actions tab shows each run, and each job's command is the one above.

| Job | What it checks |
|---|---|
| What changed | Decides which jobs run, per part of the app: a part's jobs run only when a file on its path list changed (what its image copies in, its tests and its config). A change to Markdown or `docs/` only runs nothing; a change to the workflow, or a manual run, runs everything |
| Python lint | `uv.lock` is up to date, Ruff, the import layers |
| Backend tests | The API's and the ingestion job's tests; coverage of `backend/src` under 70% fails the job |
| Evaluation tests | The evaluation tests; coverage of `evaluation/src` under 70% fails the job |
| Infra | The Pulumi program's tests |
| Frontend | `tsc`, ESLint, the Vitest unit tests with coverage, the Vite build |
| System | Starts the stack in Docker Compose with a stub language model, then runs the system tests and the Playwright tests |
| Synthea | When `synthea/` changes: builds the generator image, generates 2 patients with the pinned settings and compares their checksums with `synthea/ci-check-manifest.json`; `profile.py` and `test_patients.py` must finish on them |
| DVC | When a pointer, `.dvc/` or `data-versioning/` changes: the DVC image builds with DVC 3.67.1, `.dvc/config` pushes to the team's bucket, and every pointer's data is in the bucket (`data-versioning/check_pointers.py`; the bucket part runs once CI's read-only sign-in is set up) |
| Docker build | The `app`, `ingestion`, `evaluation` and `frontend` images whose inputs changed |

Nothing is deployed from CI, and no job calls Gemini or W&B. Only the DVC job reaches Google Cloud, to
read the DVC bucket, through a sign-in that can do nothing else ([infra/README.md](infra/README.md#read-only-sign-in-for-cis-dvc-check)).

### Continuous deployment

After CI passes on a push to `master`, [`.github/workflows/cd.yml`](.github/workflows/cd.yml) deploys
that commit: it signs in to Google Cloud through Workload Identity Federation (no key file), runs
`pulumi up`, checks the deployed app with the [HTTP API suite](backend/tests/http_api/README.md)
through `kubectl port-forward` and through the public URL, and rolls back to the commit that ran
before if the deploy or the check fails. A change to Markdown or `docs/` only deploys nothing, and a
paused stack stays paused. [infra/README.md](infra/README.md#continuous-deployment) has the steps,
the one-time setup and how to roll back by hand.

**New data (the ML flow).** [`infra/env/datasets.yaml`](infra/env/datasets.yaml) says which dataset
each copy of `app` serves: the cluster's, which visitors use, the `live` one; the Cloud Run copy the
`candidate`. A data pull request pushes the data with DVC, lists it there and sets `candidate`. After
the merge deploys, CD copies the candidate from DVC into the bundles bucket, runs the evaluation
pipeline on the Cloud Run copy (it loads the candidate, then Tier 1 and Tier 2, each with its gate),
and, when both pass, opens a pull request that sets `live` to it. Merging that pull request promotes
it; reverting it rolls back. [infra/README.md](infra/README.md#the-ml-flow) has the details.

---

### Search index tables

The search index uses two tables:

* `chunks` holds one row per chunk: the text, its embedding, the patient, and the FHIR IDs it comes from.
* `chunk_datasets` holds one row per dataset: the embedding model and the number of chunks.

Ingestion creates and fills these tables.
The search API only reads them.
`scripts/ehr-db-schema.sql` does not define them.

Ingestion and the search API must use the same embedding model; before each search, the API
checks the model in `chunk_datasets`. Locally, by default, the tables are in `ehr_db` with
`all-MiniLM-L6-v2` (384 dimensions). With `compose.bge.yaml`, and in the cloud, they are in
`ehr_db_bge` with `BAAI/bge-base-en-v1.5` (768 dimensions): a pgvector column holds one vector size,
so each model has its own database.

The team plans one table design for patient content and one for medical knowledge.
