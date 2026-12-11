# HTTP API suite

Every route of the app called over real HTTP on a running stack: 14 routes in 18 tests. The
integration tests in `../integration/` run the API inside the test process; this suite checks
the deployed thing, so CD runs it after each deploy.

| File | Routes | Writes |
|---|---|---|
| `test_health_and_auth.py` | `/health`, `/auth/login`, `/auth/patients`, `/auth/switch` | no |
| `test_records_and_search.py` | `/me/records`, `/me/records/{type}`, `/rag/search`, `/rag/query`, `/rag/chunks` | no |
| `test_ask.py` | `/me/ask` (one model call) | no |
| `test_signup_and_uploads.py` | `/patients`, `POST`/`GET`/`DELETE /me/documents` | yes: one new patient per run |

Two markers pick the tests for a deployed stack:

- **`writes`**: the test creates a patient or uploads records, so it never runs on the deployed stack.
- **`public`**: the test calls only the routes the frontend's nginx forwards to app
  ([`default.conf.template`](../../../frontend/nginx/default.conf.template)), so it also passes
  through the public URL. The other tests need app itself: nginx answers `/health` on its own and
  returns 404 for `/rag/*` and `/me/documents`. The `public` tests log in three times, under
  nginx's limit of 10 logins a minute per client.

## Where it runs

| Where | What | Model |
|---|---|---|
| Pull request (CI job `system`) | everything, against the Compose stack | the stub (`LANGUAGE_MODEL=test`) |
| After each deploy ([CD](../../../.github/workflows/cd.yml)), through `kubectl port-forward` to the Service `app` | `-m "not writes"`: 14 tests, no patient is created | the real one, one question |
| After each deploy (CD), through the public URL | `-m "public and not writes"`: 9 tests | the real one, one question |

## Settings

| Variable | |
|---|---|
| `MAP_HTTP_API_URL` | The app's root, without `/api/v1`. Unset: every test is skipped |
| `MAP_HTTP_ADMIN_PASSWORD` | The admin's password |
| `MAP_HTTP_PATIENT_ID` | A patient with records. CI: the fixture patient `0f1e2d3c-0000-4000-8000-000000000001` |
| `MAP_HTTP_PATIENT_PASSWORD` | That patient's password. A seeded patient has the demo password |
| `MAP_HTTP_ID_TOKEN` | Optional: a Google identity token for a private Cloud Run app |
| `MAP_HTTP_BUNDLE` | Optional: the file the upload test sends. Default: `e2e/fixtures/bundle.json` |

## Run it locally

With the CI stack up and the fixture patient loaded (see [e2e/README.md](../../../e2e/README.md)),
from the repo root in bash:

```bash
export MAP_HTTP_API_URL=http://localhost:8000
export MAP_HTTP_PATIENT_ID=0f1e2d3c-0000-4000-8000-000000000001
export MAP_HTTP_ADMIN_PASSWORD="$(grep '^ADMIN_PASSWORD=' backend/.env.local-docker | cut -d= -f2-)"
export MAP_HTTP_PATIENT_PASSWORD="$(grep '^DEMO_PATIENT_PASSWORD=' backend/.env.local-docker | cut -d= -f2-)"
uv run pytest backend/tests/http_api -v
```

Against a stack that must not get test patients, add `-m "not writes"`; through a frontend's URL,
`-m "public and not writes"`.
