# Evaluation pipeline on Vertex AI

Updated after milestone 3 for the current system. The version handed in for milestone 3 is [milestone-3/evaluation-pipeline.md](../milestone-3/evaluation-pipeline.md).

A Vertex AI pipeline scores the record search of the deployed `app` with the Tier 1 questions, logs
the run to W&B, and fails when Recall@8 on the dev questions is under 0.7. It is our MS3 workflow on
Vertex AI Pipelines. The first full run, on 2026-11-14, scored Recall@8 0.751 on 44 dev questions in
about 5 minutes.

## How a run works

```mermaid
flowchart TD
    subgraph vertex ["Vertex AI Pipelines run, as the service account map-pipeline"]
        ingest["1 ingest<br>runs the ingestion job"] --> select["2 select questions<br>keeps the patients app serves"]
        select --> evaluate["3 evaluate search<br>Tier 1, K = 8"]
        evaluate --> gate["4 gate<br>Recall@8 at least 0.7?"]
    end
    ingest -->|starts, waits| job["ingestion job<br>(Cloud Run)"]
    bundles[("Bundles bucket<br>synthea-boston-v2")] --> job
    job -->|adds missing data only| live[("Live Cloud SQL and HAPI")]
    select -->|patient list| app["app<br>(Cloud Run)"]
    evaluate -->|record search| app
    app --> live
    evaluate -->|run, metrics, artifacts| wandb["W&B project map-eval"]
```

Each step is a container of the evaluation image (`evaluation/Dockerfile`) that runs one command of
`map_evaluation.pipeline.steps`. No step is cached, so each run measures the stack as it is.

## Data

All data is synthetic (Synthea) and already in the project.

| Data | Where | Used by |
|---|---|---|
| FHIR bundles, 20 patients | `gs://ac215-map-data-bundles/synthea-boston-v2/`, uploaded from DVC `data/raw/synthea-boston-v2` | Step 1: the `ingestion` job loads 5 of them |
| Tier 1 questions: 266 for 20 patients | `evaluation/datasets/tier1.v2.jsonl`, built into the image | Step 2 keeps the 5 cloud patients' 73 questions: 44 dev, 29 test |
| Patient list | `app`, `GET /api/v1/auth/patients`, after an admin login with the secret `admin-password` | Step 2, so the questions follow what `ingestion` loaded |

The gate uses the dev split only, because test patients stay out of any tuning. `--split test` is
for a final run.

## Where data is ingested

Into the live stack: there is one environment, so step 1 writes to the same Cloud SQL (`ehr_db_bge`) and
HAPI that `app` serves. The job runs as Pulumi defines it, without `--force` or `--reset`: it skips
patients and chunks already loaded, and deletes nothing. With an unchanged bucket it writes nothing.
The same rule means it can't replace changed data; that needs a versioned index (MS5).

## Where the results are

| Where | What |
|---|---|
| W&B, `hkdubu-harvard-university/map-eval`, group `vertex-pipeline` | One run per pipeline run: the backend's settings, the git commit, the SHA-256 of the question file and of the bundles' manifest, the pipeline job name, every metric, a per-question table, and the question file and results as artifacts |
| [Vertex AI Pipelines](https://console.cloud.google.com/vertex-ai/pipelines/runs?project=ac215-map) | Each step's state, inputs, outputs and logs. A failed gate fails the run |
| `gs://ac215-map-pipeline-artifacts/pipeline-root/` | Each step's output files: the selected questions and the results JSON |
| Cloud Logging | Each step's log lines, and the `ingestion` job's |

## Components

| Component | What it does |
|---|---|
| `evaluation/src/map_evaluation/pipeline/__main__.py` | The pipeline (kfp 2.18), and `compile` and `submit`. `submit` reads `pulumi stack output --json` |
| `evaluation/src/map_evaluation/pipeline/steps.py` | The four steps |
| `evaluation/src/map_evaluation/pipeline/gcp.py` | The Google Cloud calls, over REST: run a job, read a secret, get an identity token for `app` |
| `infra/src/images.py` | Builds and pushes the `evaluation` image, with the git commit as a build argument |
| `infra/src/secret_store.py` | The secrets `wandb-api-key`, from the stack setting `wandbApiKey`, and `admin-password`, which the steps read to log in as the admin |
| `infra/src/service_accounts.py`, `infra/src/cloud_run.py` | What `map-pipeline` may do: call `app`, run the `ingestion` job, follow its execution, read `wandb-api-key` |

To start a run, see [Run the evaluation pipeline](../runbooks/cloud.md#run-the-evaluation-pipeline).
