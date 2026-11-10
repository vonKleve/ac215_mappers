# Error handling

| State | Last updated | Owners | Describes |
|---|---|---|---|
| Draft | 2026-11-10 | MAP team | branch `observability-3-errors` |

Every failure in MAP gets exactly one error class. The user sees a short, safe message with the
class and the trace ID. The log and the trace get the details under the same trace ID, so the
ID the user reports leads to the cause.

## Why failures needed classes

`/me/ask` used to return the exception text as its HTTP 500 body. Internal text, such as URLs and
database errors, reached the user, and no log line recorded the failure. A failing tool was
worse: it logged a warning and the agent answered anyway, with less evidence and no trace of
why. Nobody could count failures by cause, such as a Gemini quota versus HAPI being down.

## Where a question can fail

A failure happens at one of two levels:

- **Request failure:** the request ends, and the user gets an error message.
- **Tool failure:** the tool returns a message to the model, and the agent continues. If the
  record index is down, for example, the tool tells the model to use HAPI instead. The user may
  still get an answer.

```mermaid
flowchart LR
    route["API route"] --> agent["Agent loop"]
    agent --> gemini["Gemini"]
    agent --> search["Tool: record search"]
    agent --> fhir["Tool: FHIR query"]
    search --> pg[("Record index")]
    fhir --> hapi[("HAPI")]
    route -->|"login, record browser"| hapi
    gemini -.- c1["model_quota, model_error, step_limit (request)"]
    pg -.- c2["postgres_unavailable, database_error (tool in /me/ask)"]
    hapi -.- c3["hapi_unavailable, hapi_rejected (tool in /me/ask), patient_not_found"]
```

Any other error is `internal`.

## How a failure is classified and reported

```mermaid
sequenceDiagram
    participant U as Frontend
    participant R as API route
    participant A as Agent
    participant T as Record search tool
    participant L as Log and trace
    U->>R: POST /api/v1/me/ask
    R->>A: run the question
    A->>T: search_patient_records
    Note over T: Postgres unreachable
    T->>L: tool_failed, postgres_unavailable (WARNING)
    T-->>A: "search unavailable, use query_patient_fhir"
    A--xR: run fails: Gemini returned HTTP 429
    R->>L: request_failed, model_quota (ERROR)
    R-->>U: 503 with detail, error_class, trace_id
```

Three rules produce this:

1. **An error knows its class.** MAP's own errors carry it, for example
   `DatabaseConnectionError` or `RecordsUnavailableError`. `failure_class()` maps pydantic-ai's
   errors. A psycopg error without an SQLSTATE means no connection (`postgres_unavailable`);
   any other is `database_error`.
2. **`record_failure()` writes both records at once.** It marks the span as failed with
   `map.error_class`. It also logs `request_failed` or `tool_failed` with the class, the error
   type and sanitized details: no URL credentials or query strings, at most 500 characters.
3. **Routes raise `RequestFailure(class) from error`.** One exception handler turns it into the
   safe response. A middleware catches anything else as `internal`, still with a safe 500.

| Class | Meaning | HTTP | Message to the user |
|---|---|---|---|
| `model_quota` | Gemini refuses: quota or rate limit (429) | 503 | The assistant is busy right now. Try again in a minute. |
| `model_error` | Gemini fails or sends a bad response | 502 | The assistant could not answer right now. Try again. |
| `step_limit` | the agent used its 50 model requests | 500 | This question needed too many steps. Try a narrower question. |
| `postgres_unavailable` | no connection to the record index | 503 | The record search is unavailable right now. Try again in a minute. |
| `database_error` | the record index fails a query | 503 | the same |
| `hapi_unavailable` | HAPI does not answer: timeout, no connection, 5xx | 503 | The patient records are unavailable (is HAPI running?). |
| `hapi_rejected` | HAPI rejects the request: 4xx | 502 | The record server rejected the request. |
| `patient_not_found` | no patient with this ID at login | 404 | No such patient. |
| `internal` | anything else | 500 | Something went wrong. |

Login, the patient list and the `/rag` routes keep their own wording, with the same class. The
severity is ERROR for request failures. It is WARNING for tool failures and `patient_not_found`,
because a wrong ID is the user's mistake. Only `internal` failures log a stack trace.

The error body and what the frontend shows:

```json
{"detail": "The assistant is busy right now. Try again in a minute.",
 "error_class": "model_quota",
 "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736"}
```

> The assistant is busy right now. Try again in a minute. (trace ID 4bf92f3577b34da6a3ce929d0e0e4736)

## What this changes and where it falls short

- **The API contract changed.** Error bodies have three keys instead of one, and `/me/ask` no
  longer returns raw error text. `X-Trace-ID` replaces `X-Request-ID`, which only `/rag` errors
  had. Clients that read `detail` keep working.
- **Users see less, so the trace ID matters.** Finding the cause of a reported error takes the
  trace ID and access to the logs.
- **A 200 can hide a tool failure.** Only `tool_failed` lines and the span show that the answer
  had less evidence. The per-question summary event, planned after MS3, will count them.
- **Caller errors stay outside the classes.** 401, 403, 422 and an unknown record type keep
  FastAPI's standard responses. They appear only in `request_finished`.
- **A hung query does not fail.** There is no statement timeout, so `database_error` covers only
  errors that the database itself reports.
- **New kinds of failure land in `internal`** until someone gives them a class. Their stack
  trace in the log makes them easy to spot.
