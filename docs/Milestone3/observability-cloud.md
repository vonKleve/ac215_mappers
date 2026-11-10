# Observability in the cloud

| State | Last updated | Owners | Describes |
|---|---|---|---|
| Draft | 2026-11-10 | MAP team | branch `observability-4-cloud` |

On GCP, the app's JSON log lines go to Cloud Logging and its traces go to Cloud Trace. Each log
line names its trace, so the trace ID in an error message opens both. The code is the same as
on a laptop ([local observability](observability-local.md)). Only environment variables differ.

## Why the cloud needs its own setup

Cloud Run has no `docker logs` and no local viewer. Instances start and stop on their own, so
nobody can attach to one while it fails. Without structured logs and traces, a failed question
leaves only Cloud Run's request log: a status code and a latency, not the step that failed.

## What runs in the cloud

- **The app:** Cloud Run service `app`, with 0 to 2 instances. It runs as service account
  `map-app`. Callers need the `run.invoker` role; there is no public access.
- **Ingestion:** Cloud Run job `ingestion`, started by hand.
- **HAPI and the record index:** a VM and Cloud SQL. MAP does not instrument them; the app's
  spans time each call to them.

## How signals reach Cloud Logging and Cloud Trace

```mermaid
flowchart LR
    caller([Caller with run.invoker]) -->|"HTTPS, ID token"| front["Cloud Run front end"]
    front --> app["Service app (account map-app)"]
    front -->|"request log"| logging[("Cloud Logging")]
    app -->|"JSON lines on stdout"| logging
    app -->|"spans, in batches (role cloudtrace.agent)"| tracing[("Cloud Trace")]
    job["Job ingestion"] -->|"JSON lines on stdout"| logging
    logging <-.->|"trace field links a line to its trace"| tracing
```

1. **Logs.** Cloud Run sends stdout to Cloud Logging, which reads each JSON line. `severity` and
   `message` become the entry's severity and summary. `logging.googleapis.com/trace` links the
   entry to its trace, and the other keys land under `jsonPayload`. The app writes the trace
   field because Pulumi gives it `GOOGLE_CLOUD_PROJECT`.
2. **Traces.** `OTEL_TRACES_EXPORTER=gcp_trace` makes the app send its spans to Cloud Trace,
   in the background. Every request is recorded, whatever sampling Cloud Run applies.
3. **Ingestion.** The job writes log lines only: `service_started` and one `ingestion_finished`
   with counts.

The Pulumi program sets this up:

| File | Change |
|---|---|
| `infra/env/app.yaml` | `LOG_LEVEL=INFO`, `OTEL_TRACES_EXPORTER=gcp_trace` |
| `infra/env/ingestion.yaml` | `LOG_LEVEL=INFO` |
| `infra/src/cloud_run.py` | passes `GOOGLE_CLOUD_PROJECT` to the service and the job |
| `infra/src/apis.py` | enables `cloudtrace.googleapis.com` |
| `infra/src/service_accounts.py` | grants `roles/cloudtrace.agent` to `map-app` |

To turn it on, run `pulumi preview` and then `pulumi up` from `infra/`, with Cloud SQL and the
HAPI VM running. Then ask one question and follow it:

1. Copy the trace ID from the error message or the `X-Trace-ID` header.
2. In Logs Explorer, run the query below. Use the project in `infra/Pulumi.dev.yaml`.

   ```
   resource.type="cloud_run_revision"
   resource.labels.service_name="app"
   trace="projects/ac215-map/traces/<trace ID>"
   ```

3. Open the trace from any of its entries, or search for the trace ID in Trace Explorer.

Other useful filters, which also work with `gcloud logging read`:

| To find | Filter |
|---|---|
| All failures | `jsonPayload.event=("request_failed" OR "tool_failed")` |
| One error class | `jsonPayload.error_class="model_quota"` |
| Slow requests | `jsonPayload.event="request_finished" AND jsonPayload.duration_ms>10000` |
| Ingestion runs | `jsonPayload.event="ingestion_finished"` |

## What this costs and where it falls short

- **Cost stays in the free tiers.** One question makes about 10 to 20 spans. Cloud Trace bills
  only beyond 2.5 million spans a month, and Cloud Logging beyond 50 GiB per project a month.
  Both keep data for 30 days.
- **Who can read the logs can see no records.** Signals hold pseudonyms, counts and classes, so
  `roles/logging.viewer` gives no access to patient data.
- **The image is larger.** The Cloud Trace exporter adds `grpcio` and the Cloud Trace client.
- **Export must not depend on idle CPU.** The app keeps CPU between requests today, because the
  service sets CPU limits without `cpu_idle`. With `cpu_idle` on, background export would wait
  for the next request. Spans still left at shutdown are flushed then.
- **Ingestion progress lines name patients.** `print` statements in `fhir_loader.py` and
  `chunker.py` show bundle file names, which contain patient names. On Cloud Run they reach
  Cloud Logging. This breaks the privacy rule and is still open.
- **No dashboards or alerts yet.** A per-question summary event, metrics, a dashboard and alert
  rules come after MS3.
- **Not yet run on GCP.** The infrastructure is paused, so the first `pulumi up` is the first
  test.
