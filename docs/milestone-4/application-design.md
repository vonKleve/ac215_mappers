# MAP application design

The Medical Assistant Project (MAP) answers a patient's questions about their own medical record and cites the records it uses. A patient signs in, asks in a chat, and opens any cited record in a second tab. Behind the chat, a FastAPI backend runs an LLM agent that can search the patient's records two ways: by meaning, in a vector index, and exactly, on a FHIR server. All records are synthetic.

This page covers the user interface, the solution and technical architecture, the data flow, one request as a sequence diagram, the API contract and the code organization.

## 1. User interface

### Where it started: Milestone 2

The first chat was a Streamlit page. Anyone could pick a patient from a list, without logging in, and citations were plain text.

![Milestone 2: the Streamlit chat](../images/chat-ui.png)

### The primary user flow today

The React frontend replaced Streamlit. It adds login with passwords, sign-up, clickable citations, and a Records tab. The screenshots come from the local stack (`docker compose up`, http://localhost:8501).

1. **Log in.** A patient enters their patient ID and password. The admin enters only the admin password. A wrong ID or password shows the server's message, with a trace ID for the logs.

   | Login | Wrong password |
   |---|---|
   | ![Login](images/ui-1-login.jpg) | ![Error state](images/ui-6-login-error.jpg) |

2. **Or create a patient.** Sign-up asks for made-up details and a password of at least 15 characters, typed twice. It then logs in as the new patient and shows its ID once.

   ![Sign-up](images/ui-2-signup.jpg)

3. **Ask a question.** The chat sends the question with the whole conversation. A spinner shows "Searching the record…" while the agent works. The answer is typed out as it arrives, and each citation such as `[Observation/…]` becomes a link.

   ![Waiting for the answer](images/ui-3-chat-waiting.jpg)
   ![A cited answer](images/ui-4-chat-answer.jpg)

4. **Open a cited record.** A click on a citation opens the Records tab on that record type. There, the cited LDL reading is one of the patient's laboratory results, newest first.

   ![Records opened from the citation](images/ui-5-records.jpg)

5. **Admin: switch patient.** The admin starts on the first patient. The sidebar's patient picker switches to another patient, and the chat and records reset. An empty chat says what to do.

   ![Admin view with the patient picker](images/ui-7-admin.jpg)

The layout is built for desktop browsers. Every long call shows a loading indicator, every failure shows a dismissable message with its trace ID, and empty views say what to do next.

## 2. Solution architecture

Locally, Docker Compose runs four services. The data jobs run on demand.

![System architecture](../diagrams/system-architecture.png)

| Component | Role |
|---|---|
| `frontend` | nginx serves the React build and forwards the UI's `/api/` routes to `app`, so the browser talks to one origin |
| `app` | FastAPI: login and sessions, the patient's records, the chat agent, uploads |
| `hapi` | HAPI FHIR R4 server: the full records, for exact FHIR search |
| `postgres` | PostgreSQL 18 with pgvector: HAPI's storage and the chunk index |
| `synthea-generator`, `ingestion` | Data jobs: generate synthetic patients, then load, chunk and embed them |
| Gemini | The language model: the Gemini API locally, Vertex AI in the cloud |

In the cloud, the same images run on Google Cloud: `frontend` and `app` on Cloud Run, HAPI on a VM, PostgreSQL on Cloud SQL. [Cloud infrastructure](cloud-infrastructure.md) describes that deployment.

## 3. Technical architecture

| Part | Technologies |
|---|---|
| Frontend | React 19, TypeScript, Vite, react-router 7, react-markdown; served by nginx 1.28 with njs |
| API | FastAPI on Python 3.14, pydantic models, JWT sessions (PyJWT), Argon2id password hashes (argon2-cffi) |
| Agent | pydantic-ai, with Gemini 3.1 Flash-Lite |
| Retrieval | fastembed embeddings (MiniLM locally, bge-base in the cloud), PostgreSQL 18 with pgvector |
| Records | HAPI FHIR R4 |
| Data | Synthea v4.0.0, versioned with DVC in Cloud Storage |
| Evaluation | Tier 1 search and Tier 2 answer evaluation, Weights & Biases, Vertex AI Pipelines |
| Observability | OpenTelemetry traces (Cloud Trace, or Grafana locally), structured JSON logs |
| Infrastructure | Docker Compose locally; Pulumi (Python) on Google Cloud |
| Quality | pytest, pytest-cov, Ruff, import-linter, Vitest, ESLint, Playwright, GitHub Actions |

The design rests on a few patterns:

- **Layered backend, checked in CI.** `backend/src` follows hexagonal architecture: entrypoints, application, adapters, ingestion, domains. import-linter fails the build when a layer imports one it shouldn't ([code organization](#7-code-organization)).
- **One composition root.** Only `application/wiring.py` builds adapters (databases, HAPI client, embedder), so the rest of the code depends on interfaces.
- **An agent with three tools, two of them bound to one patient.** The agent searches the chunk index (`search_patient_records`) and HAPI (`query_patient_fhir`). The API takes the patient from the session and fixes it for the whole run, so no prompt can switch patients. The third tool, `look_up_medlineplus`, reads general health information from a saved MedlinePlus snapshot and sees no patient data.
- **Verifiable citations.** Each chunk carries the ID of the FHIR resource it came from, so every `[ResourceType/id]` in an answer points to a real record. A general explanation cites the MedlinePlus page it comes from with a link, e.g. `[High Blood Pressure (MedlinePlus)](https://medlineplus.gov/highbloodpressure.html)`; Tier 2 checks the link against the snapshot.
- **Same-origin frontend.** nginx forwards only the routes the UI uses, so there is no CORS, and in the cloud the backend stays private.
- **Fail at start-up, switch at runtime.** Settings have no defaults: a missing or invalid setting stops the app at start-up. Feature flags (chat, sign-up, daily question limit) change behaviour without a deploy.

## 4. Data flow

![Data flow](diagrams/data-flow.png)

1. **Source data.** Synthea generates synthetic patients as FHIR bundles. DVC versions them in Cloud Storage.
2. **Preprocessing.** The ingestion job loads each bundle into HAPI, turns each FHIR resource into one text chunk, embeds the chunks, and writes them to pgvector. A patient's own upload (`POST /api/v1/me/documents`) goes through the same steps.
3. **Inference.** For each question, the agent asks Gemini what to do. Gemini calls the tools, which return the nearest chunks or exact FHIR results for this patient only. Gemini then writes the answer with citations.
4. **API.** FastAPI checks the session, runs the agent, and returns the answer. It also serves the patient's records by type, straight from HAPI.
5. **Frontend.** The chat shows the answer, turns record citations into links to the Records tab, and opens MedlinePlus links in a new tab.

## 5. Sequence diagram: a patient logs in and asks a question

![Request flow](../diagrams/request-flow.png)

1. The browser sends the role, patient ID and password to `POST /api/v1/auth/login`.
2. `app` checks the password and that HAPI has the patient, then returns a session JWT valid for 8 hours.
3. The browser sends the whole chat to `POST /api/v1/me/ask`, with the JWT in `X-MAP-Session`.
4. `app` takes the patient from the JWT and runs the agent. Gemini calls the tools, and the tools search pgvector and HAPI for this patient only.
5. The answer comes back with `[ResourceType/id]` citations.

In the cloud, the same flow passes through the public `frontend` service, which adds its identity token for the private `app` ([request flow in the cloud](cloud-infrastructure.md#how-the-public-frontend-reaches-the-private-app)).

## 6. API contract summary

All routes are under `/api/v1`. [api.md](api.md) has every request and response field, and the running app serves its OpenAPI spec at http://localhost:8000/openapi.json, with Swagger at http://localhost:8000/docs.

| Method and path | Who | What it does |
|---|---|---|
| `POST /auth/login` | anyone | Patient ID and password, or the admin password → a session token (JWT, 8 hours) |
| `GET /auth/patients` | admin | Every patient, for the admin's picker |
| `POST /auth/switch` | admin | A session for another patient, with the same expiry |
| `POST /patients` | anyone | Sign-up: a new patient with an empty record |
| `GET /me/records` | signed in | The record types one can browse |
| `GET /me/records/{type}` | signed in | 50 records of one type, newest first |
| `POST /me/ask` | signed in | The chat: the whole conversation → an answer with citations |
| `POST`, `GET`, `DELETE /me/documents` | signed in | Upload, list and delete the patient's own FHIR JSON files |
| `POST /rag/query`, `POST /rag/search` | admin | The record search on its own, for evaluation |

Every failure returns `{detail, error_class, trace_id}` with a fixed HTTP status per error class ([error handling](error-handling.md)).

## 7. Code organization

Frontend, backend and data science code live in separate top-level folders, each with its own dependencies and Dockerfile.

```text
ac215_mappers/
├── frontend/          # React app, its nginx config and Dockerfile (UI)
├── backend/           # FastAPI app, the agent and the ingestion job (API and serving)
│   ├── src/           # five layers, below
│   └── tests/         # unit and integration tests
├── evaluation/        # Tier 1 and Tier 2 evaluation, question sets, the Vertex AI pipeline (data science)
├── e2e/               # browser end-to-end tests (Playwright)
├── synthea/           # generating the synthetic patients
├── data-versioning/   # DVC container and how the data is versioned
├── infra/             # Pulumi program for Google Cloud
├── docs/              # milestone documents, runbooks, diagrams
└── compose.yaml       # every local service, with the data jobs
```

| Backend layer | Folders | May import |
|---|---|---|
| Entrypoints | `api/`, `cli/` | application, ingestion, domains; never adapters directly |
| Application | `application/`, `agent/` | adapters, ingestion, domains |
| Adapters | `adapters/` | ingestion, domains |
| Ingestion | `ingestion/` | domains |
| Domains | `domains/` | nothing |

A layer may import only the layers below it, and the entrypoints reach the adapters only through `application/`. `uv run lint-imports` checks both rules in CI.

## 8. Testing and CI

GitHub Actions runs the linters, the unit, integration and end-to-end tests, and the Docker builds on every pull request and on `master`. [testing.md](testing.md) lists the tools, what each kind of test covers, and how to run them locally.
