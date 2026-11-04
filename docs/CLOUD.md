# MAP on Google Cloud

MAP's API runs on Cloud Run in project `ac215-map`, region `us-east1`. Two parts sit behind it,
both on private IPs only: a HAPI FHIR server on a VM, and a pgvector index in Cloud SQL.
Two separate checks protect it:

- Cloud Run's IAM check decides who may call the API.
- A signed session token (a JWT) decides which patient a call is about.

This describes the code on `cloud-deployment` at commit `96133d5`. `pulumi up` in
[`infra/`](../infra/) deploys all of it; [`infra/DEPLOY.md`](../infra/DEPLOY.md) has the steps.
The local Docker Compose setup is in [`ARCHITECTURE.md`](ARCHITECTURE.md).

The Mermaid sources of the two diagrams are `diagrams/cloud-architecture.mmd` and
`diagrams/cloud-request-flow.mmd`.

## Architecture

![Cloud architecture](diagrams/cloud-architecture.png)

Only `app`'s URL is public. Staff call the API directly, because the Streamlit frontend isn't
deployed for MS3. Arrows are calls, labeled with their protocol. Each workload reaches the Google
APIs in the bottom box with its own service account.

| Component | Runs on | Role |
| --- | --- | --- |
| `app` | Cloud Run service; 0 to 2 instances, 1 GiB | The FastAPI API: login, records and chat. It embeds questions with MiniLM, a model built into the image. |
| `ingestion` | Cloud Run job; 2 CPU, 2 GiB, started by hand | Loads FHIR bundles into HAPI, then cuts them into chunks and embeds them into `ehr_db` |
| HAPI FHIR | Compute Engine VM `hapi`; e2-medium, no public IP | Stores and searches the FHIR records, on port 8080 |
| Database | Cloud SQL for PostgreSQL 18; db-g1-small, private IP | Holds `hapi_db` for HAPI, and `ehr_db`, the record index (pgvector) |
| Gemini | Gemini API (`gemini-3.1-flash-lite`), outside the project | Chooses which tools to call, and writes the answer |
| Supporting services | Secret Manager, Artifact Registry, Cloud Storage, Cloud Logging | Hold the secrets, the images and the FHIR bundles, and collect the logs |

## Request flow

![Cloud request flow](diagrams/cloud-request-flow.png)

The caller logs in once, then sends each question with two tokens. Dashed arrows are replies.

1. **Get an identity token.** The caller runs `gcloud auth print-identity-token`. The token is
   valid for 1 hour.
2. **Log in.** The caller sends `POST /api/v1/auth/login` with a patient ID.
   - Cloud Run's front end checks the identity token and the invoker role.
   - `app` reads `Patient/<id>` from HAPI.
3. **Get a session token.** `app` returns a session JWT for that patient, valid for 8 hours.
4. **Ask.** The caller sends `POST /api/v1/me/ask` with:
   - the identity token in `Authorization`
   - the session JWT in `X-MAP-Session`
   - the whole conversation in the body
5. **Check the session.** `app` checks the JWT's signature, expiry and claims, and takes the
   patient from `sub`. A body that names a patient gets a 422.
6. **Call Gemini.** The agent sends the question to Gemini, which asks for one or both tools.
7. **Run the tools.**
   - `search_patient_records` embeds the question inside the container, and searches `ehr_db`
     for this patient's chunks.
   - `query_patient_fhir` searches HAPI, with the patient filter set by `app`.
8. **Answer.** Gemini writes the answer from the tool results, citing records like
   `[Observation/1234]`, and `app` returns it.

## Security

Every request passes two checks: Cloud Run's IAM check, then `app`'s session check. Behind them,
each workload can read only its own secrets.

| Layer | Control |
| --- | --- |
| Who may call | `app` is IAM only. The caller needs `roles/run.invoker`, granted through the stack setting `appInvokers`, and a Google identity token in `Authorization`. Cloud Run's front end checks both before the container sees the request. |
| Which patient | A session JWT in `X-MAP-Session`. It is signed with HS256 using `session-secret`, and its claims are `sub` (the patient), `role`, `iat` and `exp`. `app` accepts only HS256, requires every claim, and takes the patient from the token. It also replaces any patient filter the model writes. |
| Secrets | Pulumi generates the database passwords (32 characters) and the session key (64) into Secret Manager. Cloud Run reads them when a container starts, so they are neither in the images nor in [`infra/env/`](../infra/env/). |
| Service accounts | One per workload, each with only its own secrets and buckets ([`infra/src/service_accounts.py`](../infra/src/service_accounts.py)) |
| Network | HAPI and Cloud SQL have no public IP. Port 8080 is open only to the subnet, and SSH only through IAP (Identity-Aware Proxy). |

These gaps are known, and acceptable for synthetic Synthea data:

- **Logging in needs no password.** So the IAM check is the real boundary: any invoker can open
  any patient, and `/auth/patients` lists them all. The API must stay IAM-only.
- **A session can't be revoked before it expires.** The only way is to rotate `session-secret`,
  which ends every session.
- **Not all traffic inside the VPC is secured.** HAPI has no authentication, `app` calls it over
  plain HTTP, and the database connections don't check the server certificate.
- **Record text leaves the project.** The tool results go to the Gemini API, which `app` calls
  with a long-lived API key.

## Reliability and cost

| Concern | Design | Trade-off |
| --- | --- | --- |
| Scaling | `app` scales from 0 to 2 instances. The model is in the image, so a cold start downloads nothing. | The first request after an idle period waits for a cold start |
| Database | One zonal Cloud SQL instance (db-g1-small), with automated backups and deletion protection | No failover: losing the zone stops the app |
| HAPI | One e2-medium VM | No redundancy: while the VM is down, login and FHIR queries fail |
| Cost | Cloud Run bills only while it serves requests. The VM and Cloud SQL bill all the time. | Stop the VM and Cloud SQL between demos (not scripted yet) |

## Deployment

`pulumi up` in `infra/` deploys everything: the infrastructure, the three images, and both Cloud
Run workloads.

1. **Preview.** `pulumi preview` lists the changes. It doesn't build the images, so an image that
   may have changed shows its digest as unknown.
2. **Apply.** `pulumi up` builds the `app`, `ingestion` and `hapi` images for amd64, pushes them,
   and applies the changes. A failed build stops it before Cloud Run changes. Cloud Run runs each
   image by digest, so `app` gets a new revision only when its image changes.
3. **Load the data (by hand).** Upload the bundles to the bundles bucket, then run
   `gcloud run jobs execute ingestion --region us-east1 --wait`.

[`infra/DEPLOY.md`](../infra/DEPLOY.md) has the full commands, also for deploying into another
project. [`infra/README.md`](../infra/README.md) lists the modules.
