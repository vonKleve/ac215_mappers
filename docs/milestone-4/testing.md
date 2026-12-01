# Testing

Updated after milestone 3 for the current system. The version handed in for milestone 3 is [milestone-3/testing.md](../milestone-3/testing.md).

MAP has two kinds of tests:

1. **Unit tests** check one module at a time.
2. **Integration tests** run the whole app in the test process, with every outgoing connection
   mocked: Postgres, HAPI, Gemini and the embedding model.

```mermaid
flowchart LR
    subgraph pytest ["the pytest process"]
        unit["Unit tests"] --> module["one module"]
        integration["Integration tests"] -->|"TestClient"| app["the whole app"]
    end
    app -.-> mocks["mocks: Postgres, HAPI,
    Gemini, embedding model"]
```

| Kind | Folder | Tests | Real | Mocked |
|---|---|---|---|---|
| Unit | `backend/tests/unit`, `evaluation/tests` | 299 | one module | what it calls |
| Integration | `backend/tests/integration` | 97 | routes, sessions, agent, tools, RAG engine, adapters | Postgres, HAPI, Gemini, embedding model |
| Infra | `infra/tests` | 9 | the whole Pulumi program: the pause and teardown settings, the evaluation pipeline's access | every Google Cloud call (Pulumi mocks) |

Both kinds run on every `uv run pytest`, in about 15 seconds, without a network or Docker. The
infra tests run separately, from `infra/`, because the Pulumi program is its own uv project.
Last run, on 2026-11-21: `396 passed` (`uv run pytest`) and `9 passed` (`infra/`).

## Unit tests

Each unit test checks one module, such as the session tokens, `records.py`, the settings, the
telemetry, the agent's failure classes, the chunker or the evaluation metrics.

**Architecture tests**:  
`test_architecture.py` also runs `lint-imports` with the layer rules in `backend/pyproject.toml`.
For example, the API may call `application`, but not `adapters`.

## Integration tests

Integration tests send requests through FastAPI's `TestClient`. Each outgoing connection is mocked where the app leaves the
process:

| Connection | Mocked with |
|---|---|
| Postgres | a fake `psycopg.connect`, which answers the queries of a record search and keeps them |
| HAPI | an `httpx.MockTransport` behind both HTTP clients: `records.py`'s and the FHIR tool's |
| Gemini | pydantic-ai's `FunctionModel`, which calls chosen tools, or `TestModel` |
| Embedding model | a fixed vector, because the real model downloads on first use |

- **`test_patient_flow.py`** mocks only the connections, so everything else is the real code.
  - A patient logs in and pages through records: the test checks the parameters HAPI receives.
  - A search row of another patient never reaches the model.
  - An unreachable HAPI or Postgres gives a classified 503.
- **`test_api_contract.py`** compares the app's routes with [`api.md`](api.md): the routes,
  which ones need a session, the request and response fields, and `X-Trace-ID` on every error.
- **`test_observability_api.py`** checks the trace and log lines of a request, and that no signal
  holds the question, the record text, the answer or the patient ID.
- **The other files** test each endpoint's behavior and failures. For brevity, they replace HAPI
  and the index one layer higher, at `application/records.py` or the RAG engine.

## How to run them

```bash
uv run pytest                                  # unit and integration tests
uv run pytest backend/tests/integration        # one kind only
(cd backend && uv run lint-imports)            # the layer rules alone
(cd infra && uv run pytest)                    # the Pulumi program, with mocked cloud calls
```
