# Observability in the cloud

Updated after milestone 3 for the current system. The version handed in for milestone 3 is [milestone-3/observability-cloud.md](../milestone-3/observability-cloud.md).

On GCP, the app's JSON log lines go to Cloud Logging and its traces go to Cloud Trace. Each log
line names its trace, so the trace ID in an error message opens both.

## What is monitored & where

- **The app:** Cloud Run service `app`. It runs as service account
  `map-app`.
- **Ingestion:** Cloud Run job `ingestion`, started by hand.
- **HAPI and the record index:** a VM and Cloud SQL. MAP does not instrument them; the app's
  spans time each call to them.

| What | Where | Contents |
|---|---|---|
| Requests | Cloud Logging | each request's method, path, status and latency |
| App events | Cloud Logging | `request_finished` (route, status, duration), `request_failed` and `tool_failed` (error class), `service_started` (configuration, no secrets), `foreign_patient_filter`, and the job's `ingestion_finished` (counts) |
| Traces | Cloud Trace | one per request: the agent run, each Gemini call with its tokens, each tool call, the search steps and each HAPI request, with durations and statuses |
| Service metrics | Cloud Run's Metrics tab | request count, latencies, instance count, CPU and memory |

[Local observability](../milestone-3/observability-local.md) describes each event, and
[error handling](error-handling.md) the error classes.

## How data reaches Cloud Logging and Cloud Trace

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
   `message` become the entry's severity and summary.
2. **Traces.** `OTEL_TRACES_EXPORTER=gcp_trace` makes the app send its spans to Cloud Trace,
   in the background.
3. **Ingestion.** The job writes log lines only: `service_started` and one `ingestion_finished`
   with counts.

`pulumi` sets this up:

| File | Change |
|---|---|
| `infra/env/app.yaml` | `LOG_LEVEL=INFO`, `OTEL_TRACES_EXPORTER=gcp_trace` |
| `infra/env/ingestion.yaml` | `LOG_LEVEL=INFO` |

## How to access logs and traces

Project Owners can read everything. Anyone else needs `roles/logging.viewer` for the logs and
`roles/cloudtrace.user` for the traces. The examples use the project `ac215-map`.

To follow one request:

1. Copy its trace ID from the error message, the error body, or the `X-Trace-ID` header.
2. Open [Logs Explorer](https://console.cloud.google.com/logs/query?project=ac215-map) and run:

   ```
   resource.type="cloud_run_revision"
   resource.labels.service_name="app"
   trace="projects/ac215-map/traces/<trace ID>"
   ```

   The result holds the app's lines and Cloud Run's request log entry for that request.
3. Click the trace icon of any entry, then **View trace details**. Or filter
   [Trace Explorer](https://console.cloud.google.com/traces/explorer?project=ac215-map) by the
   trace ID.

   One question to the deployed `app` (2026-11-21): the agent, its two Gemini calls on Vertex AI,
   and the record search with its four steps.

   ![Cloud Trace of one question](images/cloud-trace-me-ask.png)

Other useful queries:

| To find | Query |
|---|---|
| All failures | `jsonPayload.event=("request_failed" OR "tool_failed")` |
| One error class | `jsonPayload.error_class="model_quota"` |
| Slow requests | `jsonPayload.event="request_finished" AND jsonPayload.duration_ms>10000` |
| Ingestion runs | `resource.type="cloud_run_job" AND jsonPayload.event="ingestion_finished"` |

The same queries work from a terminal:

```bash
gcloud logging read 'jsonPayload.event="request_failed"' --freshness 1d \
  --format 'table(timestamp, severity, jsonPayload.error_class, jsonPayload.component, trace.basename())'
```

The service metrics are on the
[Metrics tab of `app`](https://console.cloud.google.com/run/detail/us-east1/app/metrics?project=ac215-map).
MAP has no dashboards or alerts of its own yet.

## Miscellaneous

- **Reading the logs gives no access to patient data.** Signals hold pseudonyms, counts and
  error classes, never a question, an answer, record text or a patient ID.
- **Free tier usage.** One question makes about 10 to 20 spans. Cloud Trace bills
  only beyond 2.5 million spans a month, and Cloud Logging beyond 50 GiB per project a month.
  Both keep data for 30 days.
- **Traces arrive late.** Cloud Trace will inevitably have latency when recording data, especially when allocating storage.
- **The traces show the context window growing.** FHIR results stay in the conversation, so each
  Gemini call gets a longer input: from 427 to 78,800 tokens within one question, about 206,000
  in total. The logs stay small, because they never hold record text.
