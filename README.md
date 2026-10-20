# Medical Assistant Project (MAP)

MAP is a course project. It answers questions about synthetic patient records.
Each answer uses only the records of one patient.
Each answer also shows the evidence that it comes from.

All patients come from [Synthea](https://synthea.mitre.org/). No real people are in the data.

---

## Technical stack

* **Backend:** FastAPI on Python 3.14, managed with [`uv`](https://astral.sh/uv).
* **Frontend:** Streamlit chat.
* **Patient records:** HAPI FHIR server (HL7 FHIR R4).
* **Search index:** PostgreSQL 18 with `pgvector`.
* **Embedding model:** `all-MiniLM-L6-v2` through fastembed. It runs locally.
* **Chat model:** Gemini, through `pydantic-ai`.
* **Containers:** Docker and Docker Compose.

---

## Directory structure

```text
ac215_mappers/
├── backend/
│   ├── Dockerfile         # Two images: "app" (the API) and "ingestion" (the data job)
│   ├── src/               # The backend code. See "Backend layers" below.
│   └── tests/             # Unit, API and integration tests
├── frontend/              # Streamlit chat. It calls the backend's agent endpoint.
├── synthea/               # Generates the synthetic patients (synthea-boston-v2)
├── scripts/               # Postgres setup: databases, users, and the ehr_db schema
├── docs/                  # Data guide and architecture, with diagrams
├── data/                  # Generated data (not in git): raw FHIR files, chunks, model cache
├── compose.yaml           # All services, started in order by one command
├── DEMO.md                # How to run and use the chat demo
├── pyproject.toml         # uv workspace (backend, frontend) and pytest settings
└── uv.lock                # Exact versions of all dependencies
```

These modules are planned, but not built yet:
an explainer, health calculators, a planner, a summariser, and a verification step.

---

## Run it locally

### What you need

* [Git](https://git-scm.com/)
* [Docker Desktop](https://www.docker.com/products/docker-desktop/) or OrbStack
* [uv](https://astral.sh/uv). You need it only to run the code or the tests outside Docker.
* A Gemini API key. The chat needs it. The search API does not.

### 1. Get the code

```bash
git clone https://github.com/vonKleve/ac215_mappers.git
cd ac215_mappers
```

### 2. Add the Gemini key

The key goes in `../secrets/secrets.env`. This folder is next to the repo, not inside it.

```bash
mkdir -p ../secrets
echo 'GEMINI_API_KEY=your-key-here' > ../secrets/secrets.env
```

### 3. Start everything

```bash
docker compose up -d
```

This one command runs the whole pipeline in order:

1. It starts Postgres and HAPI.
2. It generates the 20 patients of `synthea-boston-v2`.
3. It loads 5 of them into HAPI: the demo set, `synthea-boston-v2-demo`.
4. It splits their records into chunks and embeds the chunks into the search index.
5. It starts the app and the frontend.

The first run takes a few minutes.
It also downloads the embedding model (about 90 MB).
If a data step fails, the app does not start.

You can run the command again at any time.
It skips the patients and chunks that already exist.
[DEMO.md](DEMO.md) shows how to load all 20 patients instead.

### 4. Use it

* **Chat:** open http://localhost:8501.
* **API docs:** http://localhost:8000/docs.
* **HAPI:** http://localhost:8080/fhir/swagger-ui/.

To ask the search API about one patient:

```bash
curl -X POST http://localhost:8000/api/v1/rag/query \
  -H 'Content-Type: application/json' \
  -d '{"prompt": "What conditions does the patient have?",
       "patient_id": "bff9d9d5-ee3d-d852-9c67-36d8361a4a4a"}'
```

This patient is Rosario Ortiz.
The response has a `status`, an `answer`, and an `evidence` list.
Each line of the answer ends with the ID of its evidence.
The search returns chunks of the requested patient only.

[DEMO.md](DEMO.md) lists more test patients and example questions.

---

## Ingestion commands

The ingestion job uses a command-line tool.
You can also run the tool on your computer:

```bash
uv run python -m cli.ingest --help
uv run python -m cli.ingest stats                  # what is in the search index
uv run python -m cli.ingest search "blood pressure" --patient Rosario
```

[backend/src/ingestion/README.md](backend/src/ingestion/README.md) describes every command and the chunk format.
[docs/DATA.md](docs/DATA.md) describes the data.

---

## Run the tests

Start Postgres first. The integration tests use it.

```bash
docker compose up -d postgres
uv run pytest -q
```

The integration test creates its own schema and drops it at the end.
It does not change your data.

---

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
* A **port** is an interface (an ABC). It says what the code needs from the outside.
* Each port lives with the code that needs it.
  For example, `FhirClient` is in `ingestion/ports.py`.
* An **adapter** implements a port with one technology.
  For example, `HapiFhirClient` implements `FhirClient` over HTTP.
* Only `application/wiring.py` creates adapters.
* `api/` and `cli/` never import `adapters/` directly.

### How the rules are checked

import-linter checks the rules.
The rules are in `[tool.importlinter]` in `backend/pyproject.toml`.
The test `backend/tests/test_architecture.py` runs the check.
You can also run it by hand:

```bash
cd backend && uv run lint-imports
```

---

## Search index tables

The search index uses two tables in `ehr_db`:

* `chunks` holds one row per chunk: the text, its embedding, the patient, and the FHIR IDs it comes from.
* `chunk_datasets` holds one row per dataset: the embedding model and the number of chunks.

Ingestion creates and fills these tables.
The search API only reads them.
`scripts/ehr-db-schema.sql` does not define them.

Ingestion and the search API must use the same embedding model.
This model is `all-MiniLM-L6-v2` with 384 dimensions.
Before each search, the API checks the model in `chunk_datasets`.

The team plans one table design for patient content and one for medical knowledge.

---

## Limits

* The search uses text only. It does not read images (DICOM) or genomic data.
* The search answer copies sentences from the evidence. It is not a diagnosis or treatment advice.
* There is no login and no access control. Any caller can query any `patient_id`.
* Two datasets with the same FHIR IDs overwrite each other in `chunks`.

---

## Clean up

Stop the services:

```bash
docker compose down        # keeps the data
docker compose down -v     # also deletes the data: databases and model cache
```

Rebuild the images:

```bash
docker compose up -d --build
```

Show the logs of one service:

```bash
docker compose logs app
```
