# Observability when running locally

| State | Last updated | Owners | Describes |
|---|---|---|---|
| Draft | 2026-11-10 | MAP team | branch `observability-1-logs` |

On a laptop, the app writes each event as one JSON line on stdout, which `docker logs app-dev`
shows. Every line has the same keys, so `jq` can filter the lines by event, route or severity.

## Why plain logs were not enough

The app's logs were plain text from several libraries, each in its own format. They could not be
filtered by request, route or event. httpx also logged every FHIR search URL, and those URLs
hold the patient ID.

## What runs locally

`compose.yaml` starts the app (`app-dev`, port 8000), the frontend (`map-frontend`, 8501), HAPI
(`map-hapi`, 8080) and the record index (`postgres-dev`).

One rule covers every log line: no question, answer or record text, and no patient ID or name. A
patient appears only as a pseudonym: `p-` plus 16 hex characters. It is an HMAC of the patient
ID, keyed with the session secret.

## How the app writes its logs

```mermaid
flowchart LR
    subgraph app ["app-dev"]
        code["MAP code: events"] --> fmt["JSON formatter: pseudonym, sanitized stack"]
        libs["uvicorn; httpx warnings only"] --> fmt
    end
    fmt -->|"one JSON line per event, stdout"| logs["docker logs app-dev"]
    logs -->|"filter by event, route, severity"| jq["jq"]
```

Each line names its time, severity, service and component, then the event's own fields:

```json
{"time": "2026-11-10T14:02:11.418+00:00", "severity": "INFO", "service": "map-app",
 "component": "map.api", "message": "POST /api/v1/me/ask 200", "event": "request_finished",
 "method": "POST", "route": "/api/v1/me/ask", "status": 200, "duration_ms": 2381.4}
```

These are the app's own events:

| Event | Written when | Main fields |
|---|---|---|
| `request_finished` | every request except `/health` | method, route, status, `duration_ms` |
| `foreign_patient_filter` | the model wrote a patient filter, which the tool replaced | parameter names only |
| `service_started` | the app or an ingestion command starts | version, addresses, models, RAG settings |
| `ingestion_finished` | an ingestion run ends | outcome, bundle and chunk counts, duration |

To read them, filter the container's output with `jq`:

| To find | Command |
|---|---|
| Every request | `docker logs app-dev \| jq -R 'fromjson? \| select(.event == "request_finished")'` |
| Slow requests | `docker logs app-dev \| jq -R 'fromjson? \| select(.duration_ms > 10000)'` |
| Warnings and errors | `docker logs app-dev \| jq -R 'fromjson? \| select(.severity != "INFO")'` |

`LOG_LEVEL=DEBUG` on the app adds the debug lines.

## What this costs and where it falls short

- **Health checks leave no log line.** Compose calls `/health` every few seconds, which would bury
  everything else. Check health with `docker ps`.
- **uvicorn's access log is off.** The app writes its own line per request instead, as
  `request_finished`, without the health checks.
- **httpx logs only its warnings.** Its INFO lines named every FHIR search URL, with the patient
  ID in the query.
- **The lines of one request share no ID.** Two requests at once interleave their lines, and
  only the route and the time tell them apart.
