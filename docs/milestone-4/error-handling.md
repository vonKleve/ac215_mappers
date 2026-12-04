# Error handling

Updated after milestone 3 for the current system. The version handed in for milestone 3 is [milestone-3/error-handling.md](../milestone-3/error-handling.md).

Every failure in MAP gets exactly one error class. The user sees a short, safe message with the
class and the trace ID. The log and the trace get the details under the same trace ID, so the
ID the user reports leads to the cause.

## Where a question can fail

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

We have implemented the following error classes:

| Class | Meaning | HTTP | Message to the user |
|---|---|---|---|
| `model_quota` | Gemini refuses: quota or rate limit (429) | 503 | The assistant is busy right now. Try again in a minute. |
| `model_error` | Gemini fails or sends a bad response | 502 | The assistant could not answer right now. Try again. |
| `step_limit` | the agent used its 50 model requests | 500 | This question needed too many steps. Try a narrower question. |
| `postgres_unavailable` | no connection to the record index | 503 | The record search is unavailable right now. Try again in a minute. |
| `database_error` | the record index fails a query | 503 | the same |
| `hapi_unavailable` | HAPI does not answer: timeout, no connection, 5xx | 503 | The patient records are unavailable (is HAPI running?). |
| `hapi_rejected` | HAPI rejects the request: 4xx | 502 | The record server rejected the request. |
| `feature_paused` | an operator switched the feature off (feature flags) | 503 | This feature is paused. Try again later. Chat: "Chat is paused. Try again later." Sign-up: "Sign-up is closed right now. Try again later." |
| `daily_limit` | today's question limit is reached | 429 | Today's question limit is reached. Try again tomorrow. |
| `patient_not_found` | no patient with this ID, at admin login or admin switch | 404 | No such patient. |
| `login_failed` | a wrong password, or a patient ID that doesn't exist (the two look alike) | 401 | Wrong patient ID or password. (the admin gets "Wrong password.") |
| `internal` | anything else | 500 | Something went wrong. |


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

Locally, the errors are logged in a JSON format and are available in `docker logs`.
In the Cloud, logs are stored and accessible in Cloud Logging, traces in Cloud Trace.

## Miscellaneous

Login, the patient list and the `/rag` routes keep their own wording, with the same class. The
severity is ERROR for request failures. It is WARNING for tool failures and `patient_not_found`,
because a wrong ID is the user's mistake. `login_failed` is a deliberate refusal and logs at WARNING too; no log line, span or response carries a password. Only `internal` failures log a stack trace.

## Error example

Example of the error body and what the frontend shows:

```json
{"detail": "The assistant is busy right now. Try again in a minute.",
 "error_class": "model_quota",
 "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736"}
```

> The assistant is busy right now. Try again in a minute. (trace ID 4bf92f3577b34da6a3ce929d0e0e4736)

