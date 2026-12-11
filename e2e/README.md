# End-to-end tests

Playwright tests of the main user flows through the real frontend, against the whole stack
(Postgres, HAPI, app, nginx). The chat uses the stub model (`LANGUAGE_MODEL=test`), so no
Gemini key is needed. CI runs them in the job `system` of `.github/workflows/ci.yml`.

```bash
# From the repo root. The test stack runs as its own Compose project, map-e2e, on the usual
# ports, so stop your own stack first; its data stays
docker compose stop

docker compose -p map-e2e -f compose.yaml -f compose.ci.yaml up -d --build --wait --wait-timeout 600
# The record search needs the vector tables, which ingestion creates: load the fixture patient
# with the ingestion image (built on first use)
docker compose -p map-e2e -f compose.yaml -f compose.ci.yaml run --rm -T ingestion \
  sh -c 'python -m cli.ingest all --fhir-dir /seed --dataset "$RAG_DATASET_ID"'

cd e2e && npm ci && npx playwright install --with-deps chromium && npx playwright test && cd ..

# Remove the test stack and its volumes (only map-e2e's), then start your own again
docker compose -p map-e2e -f compose.yaml -f compose.ci.yaml down -v
docker compose start
```

nginx allows about 10 logins and sign-ups a minute per client, so wait a minute before running the
suite again on the same stack.

`MAP_E2E_BASE_URL` (frontend, default `http://localhost:8501`) and `MAP_E2E_API_URL` (app,
default `http://localhost:8000/api/v1`) point the tests at another stack. The tests create their
own patients and leave them in the stack.
