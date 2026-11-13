# Run MAP locally

This runbook runs MAP on a laptop with Docker Compose and loads five demo patients. Run every command from the repo root.

## Prerequisites

- Docker Desktop, running.
- A Gemini API key in `../secrets/secrets.env`, next to the repo folder, not inside it. Locally, `app` calls the Gemini API with this key (`LANGUAGE_MODEL` in `backend/.env.local-docker`). The file needs one line: `GEMINI_API_KEY=<your-key>`.
- The FHIR bundles in `data/raw/synthea-boston-v2`. Step 2 generates them with `synthea-generator`. DVC holds the same files: `docker compose run --rm -T dvc dvc pull data/raw/synthea-boston-v2`, which needs `../secrets/data-service-account.json` ([data versioning](../../data-versioning/README.md)).

## 1. Start the stack

This builds the images from your working tree and starts `postgres`, `hapi`, `app` and `frontend`. HAPI can take up to 3 minutes to start, and `app` waits for it.

```bash
docker compose up -d --build
```

## 2. Load the demo patients

`synthea-generator` writes the 20 patients of `synthea-boston-v2`. Then `ingestion` loads 5 of them into HAPI and the record index (pgvector), as dataset `synthea-boston-v2-demo`, and exits. The first run takes a few minutes. Running it again is safe: it skips what is already loaded.

```bash
docker compose --profile seed up --build ingestion
```

## 3. Open MAP

- Frontend: http://localhost:8501. Log in with a demo patient ID, for example `bff9d9d5-ee3d-d852-9c67-36d8361a4a4a`.
- API docs (Swagger): http://localhost:8000/docs. [api.md](../milestone-3/api.md#examples-with-curl) has curl calls for the same API.
- HAPI, the raw records: http://localhost:8080/fhir/swagger-ui/

## 4. Optional: start the trace viewer

Grafana opens at http://localhost:3000, without a login. Explore > Tempo finds a trace by the `X-Trace-ID` header of a response. [observability-local.md](../milestone-3/observability-local.md) explains the logs and traces.

```bash
docker compose -f compose.yaml -f compose.observability.yaml up -d
```

## 5. Stop the stack

The data is kept. If you started the trace viewer, add the same `-f` flags as in step 4.

```bash
docker compose down
```
