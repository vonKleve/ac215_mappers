# Making requests to APIs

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

# Passwords: locally, the values in backend/.env.local-docker; on Cloud Run, the secrets admin-password
# and demo-patient-password (gcloud secrets versions access latest --secret=<name>)
ADMIN_PASSWORD='<value>'
DEMO_PASSWORD='<value>'

# Log in as the admin, on the first patient. The patient list needs an admin session
ADMIN=$(curl -s "${AUTH[@]}" -H 'Content-Type: application/json' \
  -d "{\"role\": \"admin\", \"password\": \"$ADMIN_PASSWORD\"}" \
  "$API/api/v1/auth/login" | jq -r .token)

# The patients on HAPI, then the first one's ID
curl -s "${AUTH[@]}" -H "X-MAP-Session: $ADMIN" "$API/api/v1/auth/patients" | jq '.[:2]'
PATIENT=$(curl -s "${AUTH[@]}" -H "X-MAP-Session: $ADMIN" "$API/api/v1/auth/patients" | jq -r '.[0].patient_id')

# Log in as that patient. Later calls send the session token in X-MAP-Session
SESSION=$(curl -s "${AUTH[@]}" -H 'Content-Type: application/json' \
  -d "{\"role\": \"patient\", \"patient_id\": \"$PATIENT\", \"password\": \"$DEMO_PASSWORD\"}" \
  "$API/api/v1/auth/login" | jq -r .token)

# The record types, then the patient's three newest conditions
curl -s -w '\n' "${AUTH[@]}" -H "X-MAP-Session: $SESSION" "$API/api/v1/me/records"
curl -s "${AUTH[@]}" -H "X-MAP-Session: $SESSION" "$API/api/v1/me/records/Condition" | jq '.records[:3]'

# A question, with -i to show the X-Trace-ID header. It takes 10 seconds to a few minutes
curl -s -i "${AUTH[@]}" -H "X-MAP-Session: $SESSION" -H 'Content-Type: application/json' \
  -d '{"messages": [{"role": "user", "content": "Which conditions are in my record?"}]}' \
  "$API/api/v1/me/ask"

# As the admin: the three best chunks of the record index for that patient
curl -s "${AUTH[@]}" -H "X-MAP-Session: $ADMIN" -H 'Content-Type: application/json' \
  -d "{\"prompt\": \"cholesterol\", \"patient_id\": \"$PATIENT\", \"top_k\": 3}" \
  "$API/api/v1/rag/search" | jq '.evidence[] | {source_reference, similarity_score}'

# A classified error: 401, {"detail":"Wrong patient ID or password.","error_class":"login_failed","trace_id":"…"}
curl -s -w '\n' "${AUTH[@]}" -H 'Content-Type: application/json' \
  -d '{"role": "patient", "patient_id": "no-such-patient", "password": "wrong"}' "$API/api/v1/auth/login"
```

