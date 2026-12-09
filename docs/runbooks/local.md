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

- Frontend: http://localhost:8501. Log in with a demo patient ID, for example `bff9d9d5-ee3d-d852-9c67-36d8361a4a4a`, and the demo patients' password, or as the admin with the admin password, or create a patient with a password of your own. The local passwords (`DEMO_PATIENT_PASSWORD` and `ADMIN_PASSWORD`) are in `backend/.env.local-docker`. nginx in the `frontend` container forwards `/api/` to `app`.
- API docs (Swagger): http://localhost:8000/docs. [api.md](api.md) has curl calls for the same API.
- HAPI, the raw records: http://localhost:8080/fhir/swagger-ui/. A cited record opens at `http://localhost:8080/fhir/<Type>/<id>`, for example `/fhir/Observation/<id>`.

To try the [feature flags](feature-flags.md#on-the-local-stack) in Compose, write a JSON file such as `{"chat": false}` to `data/flags.json` and set `FEATURE_FLAGS=/app/data/flags.json` in `backend/.env.local-docker` (the commented example there). `./data` is mounted at `/app/data`, so edit the file while `app` runs; it picks up a change within 30 seconds.

## 4. Optional: start the trace viewer

Grafana opens at http://localhost:3000, without a login. Explore > Tempo finds a trace by the `X-Trace-ID` header of a response. [observability-local.md](../milestone-3/observability-local.md) explains the logs and traces.

```bash
docker compose -f compose.yaml -f compose.observability.yaml up -d
```

## 5. Stop the stack

The data is kept. If you started the trace viewer, add the same `-f` flags as in step 4.

```bash
docker compose down      # stop; the data is kept
docker compose down -v   # stop and delete all data; then load the patients again (step 2)
```

To free disk space or remove MAP from this machine, see [local-cleanup.md](local-cleanup.md).

## Work on the frontend

The Vite dev server reloads the page on every code change. It needs Node.js 22 and forwards `/api/` to the `app` on port 8000, so start the stack first (step 1).

```bash
cd frontend
npm ci          # once
npm run dev     # http://localhost:5173
npm run lint    # type check
npm run build   # production build into dist/
```

## Load all 20 patients

Step 2 loads 5 of the 20 patients, so it is quick. The other 15 include Jona Spinka, whose very long record (about half of all 20 patients' chunks) tests long lab histories. Loading all 20 takes several times longer, mostly for the embedding.

```bash
docker compose --profile seed run --rm --no-deps ingestion \
  python -m cli.ingest all --fhir-dir data/raw/synthea-boston-v2/fhir --dataset synthea-boston-v2
```
