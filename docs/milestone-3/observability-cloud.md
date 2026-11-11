# Observability in the cloud

On GCP, the app's JSON log lines go to Cloud Logging and its traces go to Cloud Trace. Each log
line names its trace, so the trace ID in an error message opens both.

## What is logged in the cloud

- **The app:** Cloud Run service `app`. It runs as service account
  `map-app`.
- **Ingestion:** Cloud Run job `ingestion`, started by hand.
- **HAPI and the record index:** a VM and Cloud SQL. MAP does not instrument them; the app's
  spans time each call to them.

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

## Miscellaneous

- **Who can read the logs can see no records.** Signals hold pseudonyms, counts and classes, we give no access to patient data.
- **Free tier usage.** One question makes about 10 to 20 spans. Cloud Trace bills
  only beyond 2.5 million spans a month, and Cloud Logging beyond 50 GiB per project a month.
  Both keep data for 30 days.
- **Logging & context window bloat.** One observed problem is that FHIR records retrieved can be massive, and they are continuously re-injected in the prompt during the conversation which bloats the logs and the context window of the LLM.
