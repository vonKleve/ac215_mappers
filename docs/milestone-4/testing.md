# Testing

Updated after milestone 3 for the current system. The version handed in for milestone 3 is [milestone-3/testing.md](../milestone-3/testing.md).

MAP is tested at four levels: unit tests of one module, integration tests of the whole API in one process, system tests against the running stack, and end-to-end tests that drive the real frontend in a browser. GitHub Actions runs all of them, with the linters, on every pull request and on `master`, and reports the results and the coverage on each run.

## Tools

| Tool | What it does |
|---|---|
| pytest, pytest-cov | Backend, evaluation and infra tests; line coverage of `backend/src` and `evaluation/src` |
| Ruff | Python linter, with its default rules, for the whole repo |
| import-linter | Checks the backend's layer rules (README, "Backend layers") |
| Vitest, Testing Library, jsdom | Frontend unit tests: components and the API client, in a simulated browser |
| TypeScript (`tsc`), ESLint | Frontend type check and linter |
| Playwright | End-to-end tests in Chromium, through the real frontend |
| Docker Compose | Starts the whole stack for the system and end-to-end tests |
| Pulumi mocks | Run the Pulumi program without Google Cloud |
| GitHub Actions | Runs everything above (`.github/workflows/ci.yml`) |

## What each kind of test covers

| Kind | Where | Tests | What is real | What is replaced |
|---|---|---|---|---|
| Unit, backend and evaluation | `backend/tests/unit`, `evaluation/tests` | 258 + 160 | one module | what it calls |
| Integration, API | `backend/tests/integration` | 209 | the whole FastAPI app through `TestClient`: routes, sessions, passwords, the agent and its tools, the RAG engine, the adapters | Postgres, HAPI, Gemini, the embedding model |
| Unit, frontend | `frontend/src/**/*.test.ts(x)` | 31 | the components and the API client in jsdom | the backend (`fetch` or the API module) |
| System | `backend/tests/integration/test_upload_compose.py`, `test_create_patient_hapi.py` | 2 | the running stack: Postgres, HAPI, `app` | the language model (stub) |
| End-to-end | `e2e/tests/flows.spec.ts` | 3 | the whole stack through the real frontend in Chromium | the language model (stub) |
| Infra | `infra/tests` | 24 | the whole Pulumi program | every Google Cloud call |

The two system tests are skipped in a plain `uv run pytest`, because they need a running stack; CI runs them in the `system` job.

Some of what each level checks:

- **Unit:** session tokens, password hashing, settings and the start-up check, feature flags, the chunker, the stub model, the evaluation metrics. `test_architecture.py` also runs `lint-imports`.
- **Integration:** every route's contract (`test_api_contract.py`), login and sign-up, the records and the search always belong to the session's patient (a body naming a patient is refused), another patient's upload can't be deleted, the daily question limit, error classes and trace IDs, and that no log line or span holds the question, a record, the answer or the patient ID.
- **Frontend unit:** login and sign-up validation, the error, empty and loading states of the chat, a citation becoming a link to Records, the typed-out answer, the admin's patient picker, and the API client's error messages and session expiry.
- **System:** a patient's FHIR upload reaches HAPI and the index, and sign-up creates a patient in a real HAPI.
- **End-to-end:** sign up and log out; a wrong password shows an error; a patient's records are listed, a question gets a cited answer, and the citation opens and marks that record.

## The stub language model

The system and end-to-end tests set `LANGUAGE_MODEL=test` (`compose.ci.yaml`), so they need no Gemini key and give the same answer every time. The stub (`backend/src/agent/stub_model.py`) calls the record search with the question, then answers with one sentence that cites the first record found. The rest of the chat path is real: the API, the session, the agent loop, the vector search, and the frontend's citation links.

## Coverage

| Code | Coverage | Gate |
|---|---|---|
| `backend/src` and `evaluation/src` | 78% (backend alone: 80%) | CI fails under 70% |
| `frontend/src` | 65% of statements | reported, no gate |

CI writes the Python coverage table into each run's summary on GitHub, and prints the frontend's in the job log.

## In CI

Every pull request and every push to `master` runs these jobs in parallel. The first job, `changes`, skips the others when only Markdown or `docs/` changed, and skips the Docker builds on a pull request that doesn't touch what the images contain.

| Job | Runs |
|---|---|
| Python | `uv sync --locked`, Ruff, `lint-imports`, the backend and evaluation tests with coverage |
| Infra | The Pulumi program's tests |
| Frontend | `npm ci`, `tsc`, ESLint, the Vitest tests with coverage, the Vite build |
| System | Builds and starts the stack with the stub model, loads a fixture patient, runs the 2 system tests and the 3 Playwright tests. On failure it uploads the Playwright report and prints the stack's logs |
| Docker build | Builds the `app`, `ingestion`, `evaluation` and `frontend` images |

## Run the tests locally

Python, from the repo root (no Docker, no network):

```bash
uv run pytest -q                                   # backend and evaluation
uv run pytest --cov=backend/src --cov=evaluation/src --cov-report=term   # with coverage
uv run ruff check .
(cd backend && uv run lint-imports)
(cd infra && uv run pytest -q)                     # the Pulumi program
```

Frontend, from `frontend/`:

```bash
npm ci
npm run typecheck && npm run lint && npm test && npm run build
npm run test:coverage                              # with coverage
```

System and end-to-end tests need Docker. [e2e/README.md](../../e2e/README.md) has the commands: they start the stack as its own Compose project with the stub model, load the fixture patient, and run Playwright.

## Last run

2026-12-02:

- Python: 629 tests, 627 passed and the 2 system tests skipped; coverage 78%.
- Infra: 24 passed.
- Frontend: 31 passed.
- System: 2 passed, against the stack.
- End-to-end: 3 passed, against the stack.
