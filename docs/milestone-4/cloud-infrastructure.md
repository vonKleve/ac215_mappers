# MAP on Google Cloud: milestone 4

This page updates [milestone 3's cloud infrastructure](../milestone-3/cloud-infrastructure.md). The main change is that the React frontend now runs in the cloud as a public Cloud Run service, `frontend`, at `https://frontend-665rkmopuq-ue.a.run.app`. The API service `app` stays private: nginx in `frontend` calls it with its own Google identity, and forwards only the routes the UI uses. The cloud also runs the best search of our evaluation, bge-base with 20 results. Login now needs a password, and feature flags and the `paused` setting can take features or the whole site offline.

## What changed since milestone 3

| Area | Milestone 3 | Milestone 4 |
|---|---|---|
| Search | MiniLM embeddings, 8 results per search, index in `ehr_db` | bge-base embeddings, 20 results per search, index in `ehr_db_bge`, since 2026-11-21 ([below](#the-deployed-search-bge-base-20-results)) |
| Frontend | Streamlit, run only on a laptop against the cloud through `gcloud run services proxy` | A React app behind nginx, deployed as the public Cloud Run service `frontend`; anyone can open the login page |
| Patients | Only the demo patients loaded by `ingestion` | Visitors can also create a patient (sign-up), and the API takes a patient's FHIR JSON uploads, kept in the bucket `ac215-map-patient-uploads`. The public frontend forwards neither uploads nor, while the `signup` flag is off, sign-ups |
| Who can call `app` | Members of `appInvokers` and `map-pipeline` | The same, plus `map-frontend`, the frontend's service account |
| Login | A patient ID or the admin's patient picker, no password | A password: the admin's, the demo patients' shared one, or a sign-up patient's own ([Security](#security)) |
| Switching features | Only by deploying | Feature flags in a bucket, read within 30 seconds ([Feature flags](#feature-flags)) |
| `paused` | Stops HAPI and Cloud SQL | Also takes `frontend` offline ([Pausing](#pausing-takes-the-site-offline)) |
| Images | 4 | 5, with `frontend` |

Everything else is unchanged: the language model (Gemini 3.1 Flash-Lite on Vertex AI), the HAPI VM, the Cloud SQL instance and the evaluation pipeline. [Milestone 3](../milestone-3/cloud-infrastructure.md) describes them.

## Components

| Component | Cloud | Description |
| --- | --- | --- |
| `frontend` | Cloud Run, public | nginx: serves the React build and forwards the UI's API routes to `app`. 1 vCPU, 512 MiB, at most 2 instances |
| `app` | Cloud Run, IAM only | The API and the agent (FastAPI). 2 vCPU, 4 GiB, at most 2 instances |
| `ingestion` | Cloud Run job | Loads the demo patients into HAPI and the record index; started by hand |
| HAPI FHIR | Compute Engine VM | The FHIR server that holds the records |
| Database | Cloud SQL for PostgreSQL | `hapi_db` for HAPI; `ehr_db_bge`, the record index; the password hashes and the daily question counter |
| Language model | Vertex AI | Gemini 3.1 Flash-Lite; `app` calls it as its service account |
| Evaluation pipeline | Vertex AI Pipelines | Tier 1 search evaluation, started by hand |
| Supporting services | Secret Manager, Artifact Registry, Cloud Storage, Cloud Logging, Cloud Trace | Secrets and passwords; the 5 images; buckets, including the feature flags file; logs and traces |

## The deployed search: bge-base, 20 results

Since 2026-11-21 the cloud runs the best setup of our Tier 2 evaluation, 85.8% correct on the test
set ([Tier 2 test results](evaluation-tier2-test.md)). `app` and `ingestion` embed with
`BAAI/bge-base-en-v1.5` (768 dimensions), and each record search gives the agent the patient's 20
closest chunks. The index has its own database, `ehr_db_bge`, because a pgvector column holds one
vector size; `ehr_db` keeps the earlier MiniLM index.

The check, through the local proxy ([cloud runbook, step 6](../runbooks/cloud.md#6-check-that-it-works)):
one search as an admin, then one question as the demo patient Rosario Ortiz.

```text
POST /api/v1/rag/search  {"prompt": "cholesterol", "top_k": 20}
{"model": "BAAI/bge-base-en-v1.5", "found": 20}

POST /api/v1/me/ask  "What is my latest LDL cholesterol?"
HTTP/1.1 200 OK
X-Trace-Id: 1319efc010e53e29b65d627dbac9f1bc
{"response": "Your latest LDL cholesterol measurement is **107.44 mg/dL**, recorded on June 17, 2026
[Observation/bff9d9d5-ee3d-d852-da69-b0e349a3d2bc]. ... an active diagnosis of hyperlipidemia
[Condition/bff9d9d5-ee3d-d852-1658-18e02f5cbade] ..."}
```

The answer is correct: it is the newest of Rosario's 7 LDL readings in her raw FHIR record, and both
citations are her records. The question's trace in Cloud Trace: Gemini on Vertex AI asks for the
record search, which reads the index metadata, embeds the question (29 ms), runs the vector search
(6 ms) and builds the context; a second Gemini call writes the answer. 2.9 s in all.

![Cloud Trace of one question: agent, Gemini calls and the record search](images/cloud-trace-me-ask.png)

## Architecture

![Cloud architecture](diagrams/cloud-architecture.png)

A visitor's browser reaches only `frontend`. `frontend` reaches `app` over HTTPS with an identity token of `map-frontend`, and Cloud Run checks that token before `app` sees the request. The team still calls `app` directly through `gcloud run services proxy`, and the evaluation pipeline calls it as `map-pipeline`. HAPI and Cloud SQL have private IPs only, so nothing outside the VPC reaches the data.

## How the public frontend reaches the private app

### Why `app` stays private

`app` accepts only callers with `roles/run.invoker`, and a browser has no Google identity to send. Making `app` public would solve that, but it would expose its whole API to the internet: file uploads, the admin's `/rag` routes, Swagger, and every route that costs model calls. So `app` stays private, and `frontend` stands in front of it. `frontend` is public, holds an identity that may call `app`, and decides which requests are worth forwarding.

### One request, step by step

![Request flow through the frontend](diagrams/frontend-request-flow.png)

1. The browser loads the React app. nginx serves `index.html` and the assets from its own image, without calling `app`.
2. The browser calls an API route on the same origin, for example `POST /api/v1/auth/login` with a patient ID and password. There is no second origin, so no CORS.
3. nginx checks the request. The route must be on the allowlist, the body at most 64 KB, and the client IP under its rate limit. Anything else ends here with 404, 413 or 429.
4. nginx asks for an identity token. An internal subrequest (`auth_request`) runs `frontend/nginx/token.js`, a small njs script (nginx's JavaScript module).
   - If a token is cached, the script returns it.
   - Otherwise it asks the metadata server for an identity token of `map-frontend` with `app`'s URL as the audience, and caches the token for 50 minutes. A token lasts 60.
   - The cache is shared by nginx's workers, so one metadata call serves every request for 50 minutes.
5. nginx forwards the request to `app`'s URL with `Authorization: Bearer <token>`. That header replaces any `Authorization` the browser sent.
6. Cloud Run's front end checks the token: signed by Google, audience `app`'s URL, and `map-frontend` has `roles/run.invoker` on `app`. Only then does `app` see the request.
7. `app` does its own checks, as in milestone 3. It verifies the password, issues an 8-hour session JWT, and later takes the patient from that JWT on every call.
8. The answer comes back through Cloud Run and nginx to the browser.

### What nginx enforces

| Rule | Value | Why |
|---|---|---|
| Route allowlist | `auth/login`, `auth/patients`, `auth/switch`, `patients`, `me/records[/{type}]`, `me/ask`; every other `/api/` path is 404 | Only what the UI uses: no uploads, no admin `/rag` routes, no Swagger |
| Body size | At most 64 KB (413 above) | A chat sends its whole history; 64 KB is about 30 exchanges, and it bounds what one question can send to the model |
| Rate limit, questions | 10 per minute per client IP, burst 3 | Each question costs model calls |
| Rate limit, login and sign-up | 10 per minute per client IP, burst 5 | Slows password guessing and mass sign-ups |
| Rate limit, other routes | 60 per minute per client IP, burst 20 | Browsing records |
| Client IP | The last `X-Forwarded-For` entry | Cloud Run appends the real client IP there, so a client can't forge it |
| `Authorization` header | Always set by nginx | A browser can't pass its own token to `app` |

The limits count per instance, and `frontend` runs at most 2. nginx answers 429 when a limit is reached, and the UI shows the error.

### The same image runs locally and in the cloud

The Compose stack uses the same `frontend` image. Only the environment differs:

| Variable | Compose | Cloud Run |
|---|---|---|
| `API_UPSTREAM` | `http://app:8000` | `app`'s URL |
| `ID_TOKEN_AUDIENCE` | unset, so no token is sent | `app`'s URL |

### When something fails

| Failure | What the visitor sees | Where to look |
|---|---|---|
| The metadata server doesn't answer | API calls fail at once with 500; the pages still load | nginx's error log in Cloud Logging: `no identity token for app` |
| `map-frontend` lost its invoker role on `app` | API calls fail with 403 from Cloud Run | The IAM policy of `app` |
| `app` fails, or Cloud SQL or HAPI is down | `app`'s own error, with its trace ID | `app`'s logs, as in milestone 3 |
| A limit is reached | 429, or 413 for a large body | Normal; see the limits above |

## Checked on 2026-12-01

These calls went to the deployed `frontend` from outside Google Cloud, with no Google credentials:

| Check | Result |
|---|---|
| Login page, `/health` | 200 |
| `GET /api/v1/auth/patients` without a session | 401 "Not signed in" from `app`: nginx's token was accepted |
| Login with a wrong password | 401 `login_failed` from `app` |
| Sign-up while the `signup` flag is off | 503 `feature_paused` |
| `/api/v1/me/documents`, `/api/v1/rag/search` | 404 from nginx; never reach `app` |
| A 70 KB chat body | 413 |
| Six quick questions from one client | 4 accepted, then 429 |
| A forged `X-Forwarded-For` | Ignored: nginx logged the real client IP |
| `app` called directly, without a Google token | 403: still private |

## Security

### Cloud security

- **Only `frontend` is public.** Its `allUsers` invoker grant is the only one in the project.
- **`app` accepts three kinds of caller:** `map-frontend`, `map-pipeline`, and the members of the stack setting `appInvokers` (project Owners can call it anyway).
- **`map-frontend` has one permission:** calling `app`. It reads no secret, bucket or database.
- **The data stays private.** HAPI and Cloud SQL have private IPs only, as in milestone 3.

### Application security

- **Every login needs a password.**
  - The admin's is the secret `admin-password`.
  - A patient created by sign-up chose its own; `app` keeps only its Argon2id hash, in the `patient_passwords` table of `ehr_db_bge`.
  - Every other patient, such as the Synthea demo patients, uses the secret `demo-patient-password`.
  - Pulumi sets both secrets from the stack settings `adminPassword` and `demoPatientPassword`, or generates them ([cloud runbook, Passwords](../runbooks/cloud.md#passwords)).
- **A wrong patient ID and a wrong password get the same 401,** so the API doesn't reveal which IDs exist.
- **Sessions are JWTs signed with `session-secret`,** valid 8 hours, as in milestone 3. The patient always comes from the session, never from the request body.
- **Limits.** There is no account lockout and no password reset. A session can't be ended before it expires; pausing chat with a feature flag stops new questions within 30 seconds.

## Feature flags

The bucket `ac215-map-app-config` holds `flags.json`, which switches features without a deploy:

| Flag | Default | When changed |
|---|---|---|
| `chat` | on | Off: questions get 503 "Chat is paused." |
| `signup` | on | Off: sign-up gets 503 "Sign-up is closed right now." |
| `daily_question_limit` | 1000 (`DAILY_QUESTION_LIMIT` in `infra/env/app.yaml`) | Once reached, questions get 429 until the next UTC day |

- **How `app` reads the file:** each instance reads it when a request needs a flag and its copy is older than 30 seconds, so no job polls the bucket.
- **Bad files are ignored:** a file `app` can't read leaves the last good flags in place.
- **Who can write it:** `map-app` can only read the file, so operators write it with their own accounts. The bucket keeps every version.
- **Current state:** in the cloud, `signup` is off.

The [feature flags runbook](../runbooks/feature-flags.md) has the steps to switch a flag and check it.

## Pausing takes the site offline

The stack setting `paused` stops the HAPI VM and Cloud SQL, as in milestone 3. It now also removes `frontend`'s public access grant, so visitors get Google's 403 page instead of a login page that can't work. `frontend` itself stays, so resuming brings the site back at the same URL, and a printed QR code keeps working.

```bash
pulumi config set paused true && pulumi up    # pause
pulumi config set paused false && pulumi up   # resume
```

## Deployment

`pulumi up` in `infra/` deploys everything, now including `frontend`:

1. **Preview.** `pulumi preview` lists the changes.
2. **Apply.** `pulumi up` builds the `app`, `frontend`, `ingestion`, `hapi` and `evaluation` images for amd64 and pushes them. Then it applies the changes. Cloud Run runs each image by digest, so a service gets a new revision only when its image changes.
3. **Open the frontend.** `pulumi stack output frontend_url` prints its URL.

The [cloud runbook](../runbooks/cloud.md) has the full steps, from a new project to a running stack.

## Resources in the console

New or changed since milestone 3. [Milestone 3's table](../milestone-3/cloud-infrastructure.md#resources-in-the-console) lists the rest.

| Resource | Name | Console |
|---|---|---|
| Cloud Run service | `frontend` | [revisions](https://console.cloud.google.com/run/detail/us-east1/frontend/revisions?project=ac215-map) |
| Cloud SQL (PostgreSQL 18: `hapi_db`, `ehr_db_bge`, `ehr_db`) | `map-db-*` | [instances](https://console.cloud.google.com/sql/instances?project=ac215-map) |
| Buckets | `ac215-map-data-bundles`, `ac215-map-pipeline-artifacts`, `ac215-map-patient-uploads`, `ac215-map-app-config` | [buckets](https://console.cloud.google.com/storage/browser?project=ac215-map) |
| Cloud Run service | `app` | [revisions](https://console.cloud.google.com/run/detail/us-east1/app/revisions?project=ac215-map) |
| Service account | `map-frontend` | [service accounts](https://console.cloud.google.com/iam-admin/serviceaccounts?project=ac215-map) |
| Image registry | `map` (`app`, `frontend`, `ingestion`, `hapi`, `evaluation`) | [Artifact Registry](https://console.cloud.google.com/artifacts/docker/ac215-map/us-east1/map?project=ac215-map) |
| Secrets | `admin-password`, `demo-patient-password`, with milestone 3's | [Secret Manager](https://console.cloud.google.com/security/secret-manager?project=ac215-map) |
| Feature flags file | `ac215-map-app-config/flags.json` | [bucket](https://console.cloud.google.com/storage/browser/ac215-map-app-config?project=ac215-map) |
