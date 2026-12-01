# MAP API

The app serves the majority of HTTP API endpoints under `/api/v1`.
The app also publishes its schema at `/docs` (Swagger) and `/openapi.json`.

## Endpoints

**On patient identification**: Client logs in with a patient ID, gets a session token, and sends it with every later call.
The token, not the request, decides which patient a call is about. 

| Method and path | Session (admin/patient) | Body → response |
|---|---|---|
| `GET /health` | none | → `{"status": "ok"}`, for probes; no trace and no log line |
| `GET /api/v1/auth/patients` | none | → `[{patient_id, label}]`: every patient on HAPI, sorted by label |
| `POST /api/v1/auth/login` | none | `{role, patient_id}` → `{token, expires_at, role, patient_id, label}` |
| `POST /api/v1/patients` | none | Sign-up: `{given, family, birth_date, gender}` → 201 `{patient_id, label}`: a new patient with an empty record, under a random UUID; 503 `feature_paused` if sign-up is switched off |
| `GET /api/v1/me/records` | any | → `{types}`: the record types one can browse |
| `GET /api/v1/me/records/{type}?offset=0` | any | → `{resource_type, offset, records: [{id, date, text}], next_offset}` |
| `POST /api/v1/me/ask` | any | `{messages: [{role, content}]}` → `{response}`; 503 `feature_paused` if chat is switched off, 429 `daily_limit` when the day's question limit is reached |
| `POST /api/v1/me/documents?file_name=` | any | the FHIR JSON file itself (a Bundle or one resource, `application/fhir+json` or `application/json`, at most 10 MB) → 201 `{upload_id, file_name, status, loaded, skipped}`; 413 too large, 415 not JSON, 422 not FHIR or another patient's data |
| `GET /api/v1/me/documents` | any | → `[{upload_id, file_name, created_at, status, resources}]`, newest first |
| `DELETE /api/v1/me/documents/{upload_id}` | any | → 204: the upload's records leave HAPI and the index; 404 if it isn't this patient's upload |
| `POST /api/v1/rag/query` | admin | Top K related documents: `{prompt, patient_id, top_k}` → `{status, answer, evidence, warnings, query_metadata}` |
| `POST /api/v1/rag/search` | admin | the same body → `{evidence, delivered_chunk_ids, context_char_budget, query_metadata, warnings}` |

## Base URL and tokens

| | Local (Compose) | Cloud Run |
|---|---|---|
| Base URL | `http://localhost:8000` | `pulumi stack output app_url` |
| Identity token | not needed | `Authorization: Bearer $(gcloud auth print-identity-token)` |
| Session token | `X-MAP-Session`, from `POST /api/v1/auth/login` | the same |

- **Identity token:** Google's proof of who the caller is. Cloud Run checks it before the request
  reaches the app. The account needs `roles/run.invoker` or project Owner, otherwise Cloud Run
  answers 401 or 403. `gcloud run services proxy app --region us-east1` adds the token for you on
  a local port.
- **Session token:** a JWT that the app signs with HS256, valid for 8 hours. Its claims are `sub`
  (the patient ID), `role` (`patient` or `admin`), `iat` and `exp`. Both roles are bound to one
  patient. Only `admin` may call `/rag/*`.

```mermaid
sequenceDiagram
    participant C as Client
    participant A as app
    C->>A: POST /api/v1/auth/login {role, patient_id}
    A-->>C: 200 {token, expires_at, role, patient_id, label}
    C->>A: POST /api/v1/me/ask, header X-MAP-Session
    Note over A: the patient is the token's sub
    A-->>C: 200 {response}, header X-Trace-ID
```

On Cloud Run, every request also carries the identity token.



- **Records:** the types are Condition, Observation, Encounter, MedicationRequest, Procedure,
  Immunization, AllergyIntolerance, CarePlan, ImagingStudy, DiagnosticReport and
  DocumentReference. A page holds up to 50 records, newest first. `next_offset` is `null` on the
  last page.
- **RAG routes:** they search the record index of the `patient_id` in the body. `/rag/query`
  lists the matching chunks as a draft answer, without a language model. `/rag/search` returns
  the ranked top K (1 to 20) before the context size limit, for `evaluation/`.

## Asking a question

`/me/ask` keeps no state, so the client sends the whole conversation each time. The last message
is the question, and the others are the history:

```json
{"messages": [
  {"role": "user", "content": "What is my latest LDL cholesterol?"},
  {"role": "assistant", "content": "Your LDL was 120 mg/dL on 2024-01-02 [Observation/obs-1]."},
  {"role": "user", "content": "And the one before?"}
]}
```
- **Citations such as `[Observation/obs-1]` are record IDs.** They match `records[].id` in
  `/me/records/{type}`.

## Responses and errors

Every response except `/health` carries an `X-Trace-ID` header. That ID finds the request's log
lines and trace ([observability in the cloud](observability-cloud.md)).

A failure that the app classifies returns `{detail, error_class, trace_id}`.
[Error handling](error-handling.md) lists the classes and their status codes. Caller errors keep
FastAPI's `{detail}` body:

| Status | When |
|---|---|
| 401 | `X-MAP-Session` is missing, invalid or expired |
| 403 | a `patient` session calls `/rag/*` |
| 404 | an unknown record type. An unknown patient at login is `patient_not_found`, also 404 |
| 422 | the body or a query parameter fails validation |
