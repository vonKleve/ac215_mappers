# Medical Assistant Project (MAP)

MAP is a course project. It answers questions about synthetic patient records.
Each answer uses only the records of one patient.
Each answer also shows the evidence that it comes from.

All patients come from [Synthea](https://synthea.mitre.org/). No real people are in the data (yet).

---

## Milestone 2 at a glance

| Deliverable | Where |
|---|---|
| Environment setup and one-command run | [Run the demo](#run-the-demo-5-patients): `docker compose --profile seed up -d` |
| Dockerfiles | `backend/Dockerfile`, `frontend/Dockerfile`, `synthea/Dockerfile.generator`, `data-versioning/Dockerfile` |
| Data versioning | DVC, tags `dataset_v1` to `dataset_v3`: [Data versioning](#data-versioning) |
| RAG pipeline: collection, chunking, vector database | [Ingestion](backend/src/ingestion/README.md), [data guide](docs/DATA.md) |
   | One retrieval, input and output | [Using the app](#4-using-the-app) |
| Logs from a pipeline run | [docs/evidence/seed-job.log](docs/evidence/seed-job.log) |
| App skeleton | Streamlit chat and FastAPI agent: [Use it](#4-use-it), [DEMO.md](DEMO.md) |
| Architecture | [How it fits together](#how-it-fits-together), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Tests | [Run the tests](#run-the-tests) |

![Running containers](docs/images/containers.png)

---

## Run the demo (5 patients)

The demo loads 5 synthetic patients and starts the chat.
It runs on a laptop with Docker. Nothing else needs to be installed.

### What you need

* [Git](https://git-scm.com/)
* [Docker Desktop](https://www.docker.com/products/docker-desktop/), running
* A bash shell: Terminal on macOS or Linux, Git Bash on Windows (it comes with Git)
* A Gemini API key for the chat. A free key from Google AI Studio works.

### 1. Get the code

```bash
git clone https://github.com/vonKleve/ac215_mappers.git
cd ac215_mappers
```

### 2. Add the Gemini key

The key goes in `../secrets/secrets.env`. This folder is next to the repo, not inside it. Replace your-key-here with your key, then run these commands to create the folder and the file:

```bash
mkdir -p ../secrets
echo 'GEMINI_API_KEY=your-key-here' > ../secrets/secrets.env
```

### 3. Start and load the demo

```bash
docker compose --profile seed up -d
```

This one command builds the images and starts every container.
Two of them are one-off jobs that prepare the demo data:

1. `synthea-generator` generates the 20 patients of the `synthea-boston-v2` dataset.
2. `ingestion` loads 5 of them, the demo set `synthea-boston-v2-demo`.
   Their records go into HAPI, and their chunks and embeddings go into the search index.

**Why generate 20 patients but load only 5?**
Generating 20 shows the data generation step and gives us a range of test cases.
Loading all 20 takes much longer, so the demo loads 5.
They were chosen to cover different cases: a lab trend, several chronic conditions,
a child, a thin record, and a lung condition.
To try other patients, change the patient IDs in `compose.yaml`,
or load all 20 as shown in [DEMO.md](DEMO.md).

The first run takes a few minutes. To watch it: `docker compose --profile seed logs -f ingestion`.
Running the command again is safe: it skips anything already loaded.

### 4. Using the app

* **Chat:** http://localhost:8501. Log in as a patient by typing a patient ID from the table below,
  or as an admin by picking any patient from the list. Neither needs a password.
  The patients appear once they are loaded into HAPI; refresh the page if it shows an error.
  After login, **Chat** answers questions and **Records** lists the patient's records by type, newest first.
* **API docs (Swagger):** http://localhost:8000/docs
* **HAPI, the raw records:** http://localhost:8080/fhir/swagger-ui/

| Patient | Patient ID | Try asking |
|---|---|---|
| Rosario Ortiz | `bff9d9d5-ee3d-d852-9c67-36d8361a4a4a` | How has my LDL cholesterol changed? |
| Corie Greenholt | `ba419d35-0dfe-8af7-347c-eebf02485a56` | What are my active conditions? |
| Antonia Garibay | `aee7bbe1-0c45-c028-1e62-1f4cdb30c273` | Do I have any cholesterol results? |
| Herschel Greenfelder | `c86c400e-ff88-a1e3-2e23-caa4d8311f47` | Summarize my health. |
| Karina Runolfsson | `35b353dd-402b-571a-d67a-af0a104d0854` | What is emphysema, and how is mine being treated? |

[DEMO.md](DEMO.md) lists the answers to expect.

![The chat answers with citations](docs/images/chat-ui.png)

**One retrieval, step by step.** The chat's answers come from a search over the patient's records.
To see that search on its own, without the LLM, use Swagger. The search accepts any patient, so it
needs an admin session:

1. Choose `POST /api/v1/auth/login`, click **Try it out**, and send
   `{"role": "admin", "patient_id": "bff9d9d5-ee3d-d852-9c67-36d8361a4a4a"}`. Copy the `token`.
2. Click **Authorize** at the top of the page and paste the token.
3. Choose `POST /api/v1/rag/query`, click **Try it out**, and send:

```json
{"prompt": "What conditions does the patient have?", "patient_id": "bff9d9d5-ee3d-d852-9c67-36d8361a4a4a", "top_k": 3}
```

The response lists the best-matching pieces of Rosario Ortiz's record.
Each one names the FHIR record it comes from (`source_reference`, e.g. `Condition/...`),
which opens in HAPI at `http://localhost:8080/fhir/<source_reference>`.

![One retrieval in Swagger](docs/images/retrieval-swagger.png)

### 5. Call the API

Every call after login sends the session token in the `X-MAP-Session` header.
The patient comes from the token, so the patient endpoints take no patient ID.

| Endpoint | Session | What it does |
|---|---|---|
| `GET /api/v1/auth/patients` | none | Every patient in HAPI, for the admin's list |
| `POST /api/v1/auth/login` | none | `{"role", "patient_id"}` returns a session token, valid for 8 hours |
| `GET /api/v1/me/records` | patient or admin | The record types one can browse |
| `GET /api/v1/me/records/{type}?offset=0` | patient or admin | 50 records of one type, newest first |
| `POST /api/v1/me/ask` | patient or admin | Ask the assistant; the body is `{"messages": [...]}`, the whole chat |
| `POST /api/v1/rag/query`, `POST /api/v1/rag/search` | admin | Search the index for any patient, without the LLM |
| `GET /health` | none | 200 while the app runs |

Log in, then browse and ask (needs `jq`):

```bash
TOKEN=$(curl -s -X POST localhost:8000/api/v1/auth/login -H 'content-type: application/json' \
  -d '{"role": "patient", "patient_id": "bff9d9d5-ee3d-d852-9c67-36d8361a4a4a"}' | jq -r .token)
curl -s -H "X-MAP-Session: $TOKEN" localhost:8000/api/v1/me/records/Condition
curl -s -X POST localhost:8000/api/v1/me/ask -H "X-MAP-Session: $TOKEN" -H 'content-type: application/json' \
  -d '{"messages": [{"role": "user", "content": "What was my last LDL result?"}]}'
```

---

## How it fits together

![System architecture](docs/diagrams/system-architecture.png)

* **Backend:** FastAPI on Python 3.14, managed with [`uv`](https://astral.sh/uv).
* **Frontend:** Streamlit chat.
* **Patient records:** HAPI FHIR server (HL7 FHIR R4).
* **Search index:** PostgreSQL 18 with `pgvector`.
* **Embedding model:** `all-MiniLM-L6-v2` through fastembed. It runs locally.
* **Chat model:** Gemini, through `pydantic-ai`.
* **Containers:** Docker and Docker Compose.

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains the diagram, the data pipeline, and the request flow.

Not built yet (Milestone 3): a citation gate that checks every cited record,
Health Math tools for trends and calculations, and an LLM veracity checker.

---

## Directory structure

```text
ac215_mappers/
├── backend/
│   ├── Dockerfile         # Two images: "app" (the API) and "ingestion" (the data job)
│   ├── pyproject.toml     # Backend dependencies (uv), with "api" and "ingestion" groups
│   ├── src/               # The backend code. See "Backend layers" below.
│   └── tests/             # Unit, API and integration tests
├── frontend/              # Streamlit chat: Dockerfile, pyproject.toml, src/app.py
├── synthea/               # Generates the synthetic patients: Dockerfile.generator, generate.sh
├── data-versioning/       # The DVC container and how we version the data
├── scripts/               # Postgres setup: databases, users, and the ehr_db schema
├── docs/                  # Architecture, data guide, diagrams, screenshots, run logs
├── data/                  # Generated data (not in git); data/raw.dvc is the DVC pointer
├── compose.yaml           # Every container, the seed jobs, and the DVC tool
├── DEMO.md                # How to run and use the chat demo
├── pyproject.toml         # uv workspace (backend, frontend) and pytest settings
└── uv.lock                # Exact versions of all dependencies

```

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
The test `backend/tests/test_architecture.py` runs it, so a wrong import fails the test suite.
By hand: `cd backend && uv run lint-imports`.

---


## Data versioning

The raw data in `data/raw` is versioned with [DVC](https://dvc.org).
Git holds only the pointer file `data/raw.dvc`.
The files are in the Google Cloud Storage bucket `gs://map-ac215-dvc/dvc_store`.
Each version is a Git tag.

| Tag | Contents | Files | Size |
|---|---|---|---|
| `dataset_v1` | Coherent: 171 patients (FHIR, DICOM, DNA) | 516 | 6.65 GB |
| `dataset_v2` | v1 + `synthea-boston-v1`: 109 Boston patients | 628 | 6.99 GB |
| `dataset_v3` | v2 + `synthea-boston-v2`: 20 patients, the source of the demo | 651 | 7.04 GB |

Which data each container uses:

| Container | Data |
|---|---|
| `synthea-generator` | Writes `data/raw/synthea-boston-v2`, byte-identical to the copy in `dataset_v3` |
| `ingestion` | Reads `data/raw/synthea-boston-v2` and loads 5 patients as `synthea-boston-v2-demo` |
| `app` | Serves `synthea-boston-v2-demo` (`RAG_DATASET_ID` in `backend/.env.local-docker`) |
| `dvc` | Pushes and pulls `data/raw` |

You do not need DVC to run the demo: the seed job generates the same files.
To pull a version with DVC, see [data-versioning/README.md](data-versioning/README.md).

![DVC status and diff](docs/images/dvc.png)

Future versions may use MIMIC-IV data. However, due to licensing and use restrictions, we could not use DVC with the MIMIC-IV dataset; it would need a different versioning approach.

Dependencies per container: `app` and `ingestion` use `backend/pyproject.toml`,
and `frontend` uses `frontend/pyproject.toml` (both locked in `uv.lock`).
`synthea-generator` runs a Java program, so it has no Python dependencies.
`dvc` pins DVC 3.67.1 in its Dockerfile.

---

## Secrets and credentials

No key is in the repository or in an image.
Keys live in `../secrets/`, next to the repository, outside the Docker build context.

| File | Used by | How the container gets it |
|---|---|---|
| `secrets.env` (`GEMINI_API_KEY`) | `app` | Compose loads it as environment variables (`env_file`) |
| `data-service-account.json` (GCS key) | `dvc` | Mounted read-only at `/secrets`; `GOOGLE_APPLICATION_CREDENTIALS` points to it |

Each teammate has their own key for the same service account.

The other settings are in `backend/.env.local-docker`.
None of them has a default in the code, so the app and the ingestion job stop at start-up and name any variable that is missing.
One of them, `SESSION_SECRET`, is the key that signs session tokens; the value in that file is for local use only.

---

## Limits

* The search uses text only. It does not read images (DICOM) or genomic data.
* The search answer copies sentences from the evidence. It is not a diagnosis or treatment advice.
* The login has no password. Anyone can log in as admin and open any patient, and
  `GET /api/v1/auth/patients` lists every patient. That is acceptable only because every record is synthetic.
* A session can't be ended early. Logging out forgets the token in the frontend,
  but the token stays valid until it expires, 8 hours after login.
* Two datasets with the same FHIR IDs overwrite each other in `chunks`.

---

## Developer guide

This part is for the team: setting up a machine, loading other data, and everyday commands. You do not need any of it to run the demo.

### Set up once

* An editor. We use [Visual Studio Code](https://code.visualstudio.com/).
* [uv](https://astral.sh/uv), to run the code and the tests outside Docker.
  Run `uv sync` once. It installs the exact versions from `uv.lock`.
* For DVC: your GCS key at `../secrets/data-service-account.json`, then `docker compose build dvc`.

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
* After changing the chunker or the embedding model, re-embed a dataset with `--reset`.
* The search index keys chunks by FHIR ID alone, so datasets that share patients
  (the Boston sets all use seed 42) take those patients from each other. Load one at a time.

### Data with DVC

DVC runs in its own container, so it does not need to be installed.

```bash
docker compose run --rm -T dvc dvc pull                             # all data for this version (~7 GB)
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

Start Postgres first. The integration tests use it.

```bash
docker compose up -d postgres
uv run pytest -q
```

The integration test creates its own schema and drops it at the end.
It does not change your data.

---

### Search index tables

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