# MAP architecture

This document shows how MAP works today. It describes the code on `master` at commit
`7b0cfb9`, not the target design. The data itself is described in [`DATA.md`](DATA.md), and the
Google Cloud deployment in [`milestone-4/cloud-infrastructure.md`](milestone-4/cloud-infrastructure.md). The
[application design](milestone-4/application-design.md) puts these diagrams together with the user interface, the
technical stack and the API contract.

There are three diagrams:

1. [System architecture](#1-system-architecture): the services and how they connect.
2. [Data pipeline](#2-data-pipeline): how synthetic patients become a searchable index.
3. [Request flow](#3-request-flow): what happens when a patient asks a question.

The Mermaid sources (`.mmd`) are in [`diagrams/`](diagrams/), next to the PNGs rendered from them.

## 1. System architecture

![System architecture](diagrams/system-architecture.png)

Everything runs with Docker Compose ([`compose.yaml`](../compose.yaml)) on one machine.

| Service | What it does | Port | How it starts |
|---|---|---|---|
| `frontend` | React chat, served by nginx, which also forwards `/api/` to `app`. The user logs in or creates a patient, asks questions and browses the records. | 8501 on the host, 8080 inside | `docker compose up -d` |
| `app` | FastAPI backend. Runs the pydantic-ai agent and embeds the question with MiniLM. | 8000 | `docker compose up -d` |
| `hapi` | HAPI FHIR R4 server. Holds the full records for exact FHIR search. | 8080 | `docker compose up -d` |
| `postgres` | Postgres 18 with pgvector. `hapi_db` stores HAPI data. `ehr_db` stores the chunk index. | 5433 on the host, 5432 inside | `docker compose up -d` |
| `synthea-generator` | Generates the synthetic patients. | – | `--profile seed` |
| `ingestion` | Loads, chunks and embeds the records. | – | `--profile seed` |
| `dvc` | Pushes and pulls `data/raw` to and from the GCS bucket. | – | `--profile tools` |

The agent calls the Gemini API (`gemini-3.1-flash-lite`). The API key and the GCS
service-account key are in `../secrets/`, outside the repository. Compose passes them to the
`app` and `dvc` containers. On Cloud Run, the agent calls the same model on Vertex AI instead,
without a key ([cloud infrastructure](milestone-3/cloud-infrastructure.md#language-model)).

## 2. Data pipeline

![Data pipeline](diagrams/data-pipeline.png)

1. **Generate.** [`synthea/generate.sh`](../synthea/generate.sh) runs Synthea v4.0.0 with seed 42.
   It writes one FHIR bundle per patient to `data/raw/`. The same settings always give the same
   files.
2. **Version.** DVC tracks `data/raw` and stores it in GCS. The git tags `dataset_v1` to
   `dataset_v3` mark each version. See [`data-versioning/README.md`](../data-versioning/README.md).
3. **Ingest.** `python -m cli.ingest all` runs three steps in order:
   - **Load:** puts each bundle into HAPI and keeps the Synthea resource IDs.
   - **Chunk:** reads `data/raw` and makes one text chunk for each FHIR resource. Patients that
     failed to load are left out.
   - **Embed and index:** embeds each chunk with `all-MiniLM-L6-v2` (384 dimensions) and writes it
     to pgvector.

HAPI and pgvector use the same resource IDs, so every citation can be checked against the
original record. The demo seed job ingests 5 of the 20 patients, as dataset
`synthea-boston-v2-demo`.

## 3. Request flow

![Request flow](diagrams/request-flow.png)

1. At login, the frontend sends a role, a password and, for a patient, a patient ID to
   `POST /api/v1/auth/login`. The API checks the password: the admin's is `ADMIN_PASSWORD`; a patient's is its
   own Argon2id hash in the `patient_passwords` table, or `DEMO_PATIENT_PASSWORD` when it has no row. It also
   checks that HAPI has the patient, and returns a session token: a JWT signed with
   `SESSION_SECRET`, valid for 8 hours. A wrong patient ID and a wrong password give the same 401.
2. The frontend sends the full chat history to `POST /api/v1/me/ask`, with the token in the
   `X-MAP-Session` header. Without a valid token, the API returns 401.
3. The API takes the patient ID from the token and fixes it for the whole run. The model cannot
   change it.
4. The agent loop asks Gemini what to do next. It stops after at most 50 model requests.
5. The agent uses four tools:
   - `search_patient_records`: a vector search in pgvector. It returns the 20 nearest chunks for
     this patient. If the index is missing or the database is unreachable, it tells the model to
     use `query_patient_fhir` instead.
   - `query_patient_fhir`: an exact FHIR search in HAPI. The code forces the search to this
     patient.
   - `find_condition_measurements`: for a condition the question names, the tests usually used to
     track it (`backend/src/agent/condition_measurements.csv`) and this patient's readings of them,
     from HAPI.
   - `look_up_medlineplus`: general health information from a saved MedlinePlus snapshot
     (`backend/src/agent/medlineplus_snapshot.json`), found by a code from the record or by words.
     It sees no patient data.

   The three record tools also name the MedlinePlus page of each condition, result or medicine
   they return that has one (its link and first sentence or two; at most 8 pages per result), found
   by the record's codes or its exact name. `CONDITION_MEASUREMENTS_TOOL=off` and
   `MEDLINEPLUS_TOOL=off` turn the tools (and these lines) off.
6. The agent returns an answer with citations in the form `[ResourceType/id]`, and MedlinePlus pages
   as links, e.g. `[High Blood Pressure (MedlinePlus)](https://medlineplus.gov/highbloodpressure.html)`.
