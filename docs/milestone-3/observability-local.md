# Observability when running locally

| State | Last updated | Owners | Describes |
|---|---|---|---|
| Draft | 2026-11-10 | MAP team | branch `observability-3-errors` |

On a laptop, the app writes each event as one JSON line on stdout. With one extra Compose file,
it also sends a trace of every request to a local viewer: Grafana, in a single container. The
trace ID that every error message ends with finds that request's trace and log lines.

## Why plain logs were not enough

A single question passes through the API, the agent loop, several Gemini calls and two tools. One
tool searches the record index, the other queries HAPI. When an answer was slow or failed, the
plain-text logs could not say which step was at fault. Nothing tied an error message to the
log lines of its request either. And the message showed raw internal text to the user.

## What runs locally

`compose.yaml` starts the app (`app-dev`, port 8000), the frontend (`map-frontend`, 8501), HAPI
(`map-hapi`, 8080) and the record index (`postgres-dev`). Three terms are used below:

- **Trace:** the record of one request, from its arrival at the app to the response.
- **Span:** one timed step inside a trace, such as one Gemini call or one HAPI search.
- **Trace ID:** 32 hex characters that name one trace. The app returns it in the `X-Trace-ID`
  header of every response and in every error body.

One rule covers every signal: no question, answer or record text, and no patient ID or name. A
patient appears only as a pseudonym: `p-` plus 16 hex characters. It is an HMAC of the patient
ID, keyed with the session secret.

## How the app reports what it does

```mermaid
flowchart LR
    dev([Developer]) -->|question| fe["map-frontend :8501"]
    fe -->|"POST /api/v1/me/ask"| app["app-dev :8000"]
    fe -->|"error message with trace ID"| dev
    app -->|"JSON lines on stdout"| logs["docker logs app-dev"]
    app -.->|"spans and log lines (OTLP)"| otlp
    subgraph viewer ["map-otel-lgtm (only with compose.observability.yaml)"]
        otlp["OTLP receiver :4318"] --> tempo[("Tempo: traces")]
        otlp --> loki[("Loki: logs")]
        tempo --> grafana["Grafana :3000"]
        loki --> grafana
    end
    dev -->|"search by trace ID"| grafana
```

The viewer is optional, and the app works the same without it:

| | Default | With the local viewer |
|---|---|---|
| Start with | `docker compose up -d` | `docker compose -f compose.yaml -f compose.observability.yaml up -d` |
| Logs | JSON lines in `docker logs app-dev` | the same, and in Loki |
| Traces | trace IDs in the log lines, nothing exported | in Tempo |

The override sets three variables on the app: `OTEL_TRACES_EXPORTER=otlp`,
`OTEL_LOGS_EXPORTER=otlp` and `OTEL_EXPORTER_OTLP_ENDPOINT`. An app run outside Compose can use
the same viewer with the endpoint `http://localhost:4318`.

One question produces this trace. Spans hold counts, durations and statuses, never text:

```
POST /api/v1/me/ask                 patient pseudonym, chat turn, status
└─ invoke_agent agent               total tokens
   ├─ chat gemini-3.1-flash-lite    one span per model call: duration, tokens
   ├─ execute_tool search_patient_records     number of results
   │  ├─ read index metadata
   │  ├─ embed query
   │  ├─ vector search              top_k, results
   │  └─ build context              results cut by the size limit
   └─ execute_tool query_patient_fhir         truncated, one page of several
      └─ HAPI request               resource type, HTTP status (never the URL)
```

The log lines carry the trace ID of their request. These are the app's own events:

| Event | Written when | Main fields |
|---|---|---|
| `request_finished` | every request except `/health` | method, route, status, `duration_ms` |
| `request_failed`, `tool_failed` | a step fails ([error handling](error-handling.md)) | `error_class`, error type, sanitized details |
| `foreign_patient_filter` | the model wrote a patient filter, which the tool replaced | parameter names only |
| `service_started` | the app or an ingestion command starts | version, addresses, models, RAG settings |
| `ingestion_finished` | an ingestion run ends | outcome, bundle and chunk counts, duration |

To follow one request:

1. Start the stack with the local viewer.
2. Ask a question at http://localhost:8501.
3. Copy the trace ID from the `X-Trace-ID` header, or from an error message, which ends with
   "(trace ID …)".
4. Open Grafana at http://localhost:3000, go to **Explore**, pick **Tempo**, and search for the
   trace ID.
5. In **Explore**, pick **Loki** and run `{service_name="map-app"} |= "<trace ID>"`.

Without the viewer, filter the container's output instead:
`docker logs app-dev | jq -R 'fromjson? | select(.trace_id == "<trace ID>")'`.

## What this costs and where it falls short

- **A viewer that is down never fails a request.** The app exports in the background, so it logs
  a warning and goes on. Spans sent before the viewer is ready are dropped.
- **The viewer keeps data only while its container exists.** It has no volume, so
  `docker compose down` deletes all traces and logs. That suits debugging, not history.
- **Health checks leave no trace and no log line.** Compose calls `/health` every few seconds,
  which would bury everything else. Check health with `docker ps`.
- **Log lines sent to Loki follow the same privacy rules as stdout.** OpenTelemetry's log handler
  skips the formatter, so the app gives it the formatted JSON line. A test checks that neither
  the patient ID nor URL credentials reach it.
- **Steps 4 and 5 above have not been run against the viewer image yet.** Tests check the spans
  and lines the app produces, not Grafana.
