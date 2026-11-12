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
| `GET /api/v1/me/records` | any | → `{types}`: the record types one can browse |
| `GET /api/v1/me/records/{type}?offset=0` | any | → `{resource_type, offset, records: [{id, date, text}], next_offset}` |
| `POST /api/v1/me/ask` | any | `{messages: [{role, content}]}` → `{response}`; an admin also gets `tool_calls` |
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
- **An admin session also gets `tool_calls`:** every tool the agent called for this answer, as
  `[{tool, args, output}]`, with the tool's full output. `evaluation/` uses it to see what the
  answer was written from. A patient's response has no such field.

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

## Examples with curl

The same calls work against the local stack and against Cloud Run. Only the base URL differs,
and Cloud Run also needs your Google identity token on every call. The examples use `jq`.

First, choose the target by running one of these two pairs of lines:

```bash
# Local: the Compose stack (docker compose up -d)
API=http://localhost:8000
AUTH=()

# Cloud Run: an identity token, valid for 1 hour, from an account with roles/run.invoker
API=$(gcloud run services describe app --region us-east1 --format 'value(status.url)')
AUTH=(-H "Authorization: Bearer $(gcloud auth print-identity-token)")
```

While `gcloud run services proxy app --region us-east1 --port 8090` runs, `API=http://localhost:8090`
with `AUTH=()` also reaches Cloud Run, because the proxy adds the token.

Then make the calls:

```bash
# Health: {"status":"ok"}
curl -s -w '\n' "${AUTH[@]}" "$API/health"

# The patients on HAPI, then the first one's ID
curl -s "${AUTH[@]}" "$API/api/v1/auth/patients" | jq '.[:2]'
PATIENT=$(curl -s "${AUTH[@]}" "$API/api/v1/auth/patients" | jq -r '.[0].patient_id')

# Log in as that patient. Later calls send the session token in X-MAP-Session
SESSION=$(curl -s "${AUTH[@]}" -H 'Content-Type: application/json' \
  -d "{\"role\": \"patient\", \"patient_id\": \"$PATIENT\"}" \
  "$API/api/v1/auth/login" | jq -r .token)

# The record types, then the patient's three newest conditions
curl -s -w '\n' "${AUTH[@]}" -H "X-MAP-Session: $SESSION" "$API/api/v1/me/records"
curl -s "${AUTH[@]}" -H "X-MAP-Session: $SESSION" "$API/api/v1/me/records/Condition" | jq '.records[:3]'

# A question, with -i to show the X-Trace-ID header. It takes 10 seconds to a few minutes
curl -s -i "${AUTH[@]}" -H "X-MAP-Session: $SESSION" -H 'Content-Type: application/json' \
  -d '{"messages": [{"role": "user", "content": "Which conditions are in my record?"}]}' \
  "$API/api/v1/me/ask"

# As an admin: the three best chunks of the record index for that patient
ADMIN=$(curl -s "${AUTH[@]}" -H 'Content-Type: application/json' \
  -d "{\"role\": \"admin\", \"patient_id\": \"$PATIENT\"}" \
  "$API/api/v1/auth/login" | jq -r .token)
curl -s "${AUTH[@]}" -H "X-MAP-Session: $ADMIN" -H 'Content-Type: application/json' \
  -d "{\"prompt\": \"cholesterol\", \"patient_id\": \"$PATIENT\", \"top_k\": 3}" \
  "$API/api/v1/rag/search" | jq '.evidence[] | {source_reference, similarity_score}'

# A classified error: 404, {"detail":"No such patient.","error_class":"patient_not_found","trace_id":"…"}
curl -s -w '\n' "${AUTH[@]}" -H 'Content-Type: application/json' \
  -d '{"role": "patient", "patient_id": "no-such-patient"}' "$API/api/v1/auth/login"
```
