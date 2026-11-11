# MAP on Google Cloud

Medical Assistant Project (MAP) deployment to the cloud.


MAP deploys to Google Cloud Platform (GCP) using `pulumi`. 
The following components are deployed:

| Component | Cloud | Description |
| --- | --- | --- |
| `app` | Cloud Run | Main application served by Fast API |
| `ingestion` | Cloud Run | Data ingestion job launched manually |
| HAPI FHIR | Compute Engine VM |  Pre-built FHIR application for CRUD operations on structured medical data |
| Database | Cloud SQL for PostgreSQL | Holds `hapi_db` for HAPI, and `ehr_db`, the record index |
| Supporting services | Secret Manager | Holds credentials, encryption keys |
| Supporting services | Artifact Registry | Holds docker images which are deployed in Cloud Run or Compute Engine VM |
| Supporting services | Cloud Storage | Buckets storage - data bundles, `pulumi` state |
| Supporting sevices | Cloud Logging | Collecting logs |
| Supporting services | Cloud Trace | Collecting traces |


## Security

### Cloud Security

Cloud Run instances are open to the internet, every call must contain Google identity token.
The caller needs `roles/run.invoker`, granted through the stack setting `appInvokers`, and a Google identity token in `Authorization`


HAPI VM and Cloud SQL are using private IPs only, reachable exclusively by the Cloud Run instances.

Cloud SQL databases are protected by user-password authentication, initially set up by `pulumi` and stored in Secret Manager. Cloud Run retrieves them when a container starts.


### Application Security

Cloud Run instances of the main application use JWT token to decide which patient the call is about.
It is passed in `X-MAP-Session` header and signed with HS256 using `session-secret`. It contains the following claims: `sub` (patient), `role` (admin/patient), `exp` (expiration), `iat`.
Currently, patients do not have to enter password to self-authenticate, only their Patient ID, but JWT usage is a step in that direction.


## Architecture

![Cloud architecture](diagrams/cloud-architecture.png)

Only `app`'s URL is public. API is reachable directly, because the Streamlit frontend isn't
deployed for MS3. Arrows are calls, labeled with their protocol. Each workload reaches the Google
APIs in the bottom box with its own service account.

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

[`infra/DEPLOY.md`](../../infra/DEPLOY.md) has the full commands, also for deploying into another
project. [`infra/README.md`](../../infra/README.md) lists the modules.
