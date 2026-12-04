# Evaluation pipeline on Vertex AI

Updated after milestone 3 for the current system. The version handed in for milestone 3 is [milestone-3/evaluation-pipeline.md](../milestone-3/evaluation-pipeline.md).

A Vertex AI pipeline loads the demo data, then evaluates the deployed `app` in two tiers, side by
side, and logs both to W&B:

- **Tier 1, the record search:** scores the search with the Tier 1 questions, and fails when Recall@8
  on the dev questions is under 0.7. The first full run, on 2026-11-14, scored Recall@8 0.751 on 44
  dev questions in about 5 minutes; with bge-base, the run of 2026-12-03 UTC scored 0.901.
- **Tier 2, the answers (new in milestone 4):** asks `app` the EV-1 dev questions as each patient,
  judges the answers with Gemini on Vertex AI, and fails when citation validity, groundedness or
  behavior is under its bar. Its first cloud run, on 2026-12-03 UTC, passed:
  [the first run with Tier 2](#the-first-run-with-tier-2).

## How a run works

```mermaid
flowchart TD
    subgraph vertex ["Vertex AI Pipelines run, as the service account map-pipeline"]
        ingest["1 ingest<br>runs the ingestion job"] --> select["2 select questions<br>keeps the patients app serves"]
        select --> evaluate["3 evaluate search<br>Tier 1, K = 8"]
        evaluate --> gate["4 gate<br>Recall@8 at least 0.7?"]
        ingest --> ask["tier 2: ask<br>EV-1 dev questions, as each patient"]
        ask --> judge["tier 2: judge<br>Gemini on Vertex AI"]
        judge --> gate2["tier 2: gate<br>citations, groundedness, behavior"]
    end
    ingest -->|starts, waits| job["ingestion job<br>(Cloud Run)"]
    bundles[("Bundles bucket<br>synthea-boston-v2")] --> job
    bundles -->|FHIR fields of cited records| ask
    bundles --> judge
    job -->|adds missing data only| live[("Live Cloud SQL and HAPI")]
    select -->|patient list| app["app<br>(Cloud Run)"]
    evaluate -->|record search| app
    ask -->|/me/ask, as each patient| app
    judge -->|cited chunks, /rag/chunks| app
    app --> live
    judge -->|judge calls| gemini["Gemini on Vertex AI"]
    evaluate -->|run, metrics, artifacts| wandb["W&B project map-eval"]
    judge -->|run, scores, answers| wandb
```

Each step is a container of the evaluation image (`evaluation/Dockerfile`) that runs one command of
`map_evaluation.pipeline.steps`. No step is cached, so each run measures the stack as it is.

## Tier 2 steps

| Step | What it does |
|---|---|
| `tier 2: ask` | Checks that `app` serves the EV-1 patients, copies their FHIR bundles from the bucket, and asks each dev question through `POST /api/v1/me/ask`, logged in as the patient. Scores each answer in code: citation validity, gold recall, the expected facts, and whether it says the record has nothing when it doesn't |
| `tier 2: judge` | Gemini (`gemini-3.8-flash`) on Vertex AI, as `map-pipeline` with no API key, scores groundedness, relevance and advice. Its evidence for each cited record is the chunk text from `app`'s `POST /api/v1/rag/chunks` (the pipeline can't reach Cloud SQL's private IP) and the record's FHIR fields from the bundle. Logs the run to W&B |
| `tier 2: gate` | Fails the run when citation validity is under 0.95, groundedness under 0.9 or behavior under 0.8, or when one of them wasn't measured |

The bars leave a margin under the milestone 3 EV-1 dev scores (0.986, 0.955 and 1.0), since a run
asks 30 questions once. Behavior is 0.8 for now: with 20 search results, MAP reports a past medicine
from a clinical note as current (`antonia-meds`), so 0.9 would leave no room for one more miss. It
goes back to 0.9 once that is fixed. Fact accuracy and gold recall are logged but don't gate: list
questions still miss items, a known weakness rather than a broken deploy.

Pipeline settings, each with a default: `tier2_runs` (1, how often each question is asked),
`judge_model` (`google-cloud:gemini-3.8-flash`), `tier2_min_citation_validity` (0.95),
`tier2_min_groundedness` (0.9) and `tier2_min_behavior` (0.8).

## The first run with Tier 2

Run `map-eval-tier1-20261203-032012`, started 2026-12-03 03:20 UTC (Dec 2, 10:20 PM ET), took 11.5 minutes: 3 for ingest, then Tier 1
(4.5) and Tier 2 (8: 4 to ask, 4 to judge) side by side. Both gates passed:

| Tier | Score | Bar |
|---|---|---|
| 1 | Recall@8 0.901, on 44 dev questions | 0.7 |
| 2 | Citation validity 0.962 | 0.95 |
| 2 | Groundedness 0.901 | 0.9 |
| 2 | Behavior 1.0 | 0.8 |

Not gated: fact accuracy 0.774, gold recall 0.741, relevance 0.983. The median answer took 2.05 s.
W&B: [tier2-dev](https://forge.coreweave.com/wandb/hkdubu-harvard-university/map-eval/runs/3zisnyyc),
[tier1-dev-k8](https://forge.coreweave.com/wandb/hkdubu-harvard-university/map-eval/runs/u2x9tpp1).

![Tier 2 scores of the first cloud run in W&B](images/wandb-tier2-pipeline-summary.png)

The W&B run's [overview](images/wandb-tier2-pipeline-overview.png) shows it ran on a Vertex AI
worker as the pipeline's `judge` step, in group `vertex-pipeline`; its
[config](images/wandb-tier2-pipeline-config.png) shows the cloud `app`, bge-base, the judge on
Vertex AI (`google-cloud:gemini-3.8-flash`) with its evidence from `app`, and the commit.

Groundedness passed by 0.001. The judge found unsupported claims in 4 of the 30 answers, three of
them from how MAP cites: a record ID cut short (`DiagnosticReport/8b66a36e...`), a clinical note cited
by its date instead of its ID, and a claim with no citation. The fourth lists conditions as resolved
that its cited records don't show as resolved. Citing full record IDs is the next fix in the agent.

## Data

All data is synthetic (Synthea) and already in the project.

| Data | Where | Used by |
|---|---|---|
| FHIR bundles, 20 patients | `gs://ac215-map-data-bundles/synthea-boston-v2/`, uploaded from DVC `data/raw/synthea-boston-v2` | Step 1: the `ingestion` job loads 5 of them. Tier 2 reads the cited records' FHIR fields |
| Tier 1 questions: 266 for 20 patients | `evaluation/datasets/tier1.v2.jsonl`, built into the image | Step 2 keeps the 5 cloud patients' 73 questions: 44 dev, 29 test |
| Tier 2 questions: EV-1, 50 for the 5 demo patients | `evaluation/datasets/ev-1.jsonl`, built into the image | Tier 2 asks the 30 dev questions: 20 to answer, 7 whose answer is not in the record, 3 asking for advice MAP must decline |
| Patient list | `app`, `GET /api/v1/auth/patients`, after an admin login with the secret `admin-password` | Step 2 and `tier 2: ask`, so the questions follow what `ingestion` loaded |
| Passwords | Secret Manager: `admin-password`, `demo-patient-password` | The admin login of step 2 and both Tier 2 steps; Tier 2 logs in as each patient with the demo one |

Both tiers use the dev split only, because test patients stay out of any tuning. `--split test` is
for a final run.

## Where data is ingested

Into the live stack: there is one environment, so step 1 writes to the same Cloud SQL (`ehr_db_bge`) and
HAPI that `app` serves. The job runs as Pulumi defines it, without `--force` or `--reset`: it skips
patients and chunks already loaded, and deletes nothing. With an unchanged bucket it writes nothing.
The same rule means it can't replace changed data; that needs a versioned index (MS5).

## Where the results are

| Where | What |
|---|---|
| W&B, `hkdubu-harvard-university/map-eval`, group `vertex-pipeline` | Tier 1: one run per pipeline run, with the backend's settings, the git commit, the SHA-256 of the question file and of the bundles' manifest, the pipeline job name, every metric, a per-question table, and the question file and results as artifacts. Tier 2: one run `tier2-dev`, with the backend's dataset and embedding model, the judge model, where the evidence came from, the git commit and the question file's hash, every score by question type, and a table of every answer with its scores and the judge's reasons |
| [Vertex AI Pipelines](https://console.cloud.google.com/vertex-ai/pipelines/runs?project=ac215-map) | Each step's state, inputs, outputs and logs. A failed gate fails the run |
| `gs://ac215-map-pipeline-artifacts/pipeline-root/` | Each step's output files: the selected questions and the Tier 1 results; the Tier 2 answers, before and after the judge |
| Cloud Logging | Each step's log lines, and the `ingestion` job's |

## Components

| Component | What it does |
|---|---|
| `evaluation/src/map_evaluation/pipeline/__main__.py` | The pipeline (kfp 2.18), and `compile` and `submit`. `submit` reads `pulumi stack output --json` |
| `evaluation/src/map_evaluation/pipeline/steps.py` | The seven steps: four for Tier 1, three for Tier 2 |
| `evaluation/src/map_evaluation/pipeline/gcp.py` | The Google Cloud calls, over REST: run a job, read a secret or a bucket file, get an identity token for `app` |
| `evaluation/src/map_evaluation/tier2.py`, `judge.py` | The Tier 2 runner and judge, the same code as on a laptop. A `google-cloud:` judge model calls Vertex AI; `--base-url` reads the cited chunks from `app` |
| `backend/src/api/v1/rag.py` | `POST /api/v1/rag/chunks`, admins only: the chunk text of cited records, for the judge |
| `infra/src/images.py` | Builds and pushes the `evaluation` image, with the git commit as a build argument |
| `infra/src/secret_store.py` | The secrets `wandb-api-key`, from the stack setting `wandbApiKey`, and `admin-password` and `demo-patient-password`, which the steps read to log in |
| `infra/src/service_accounts.py`, `infra/src/cloud_run.py` | What `map-pipeline` may do: call `app`, run the `ingestion` job, follow its execution, call Gemini on Vertex AI, read `wandb-api-key` and both passwords |

To start a run, see [Run the evaluation pipeline](../runbooks/cloud.md#run-the-evaluation-pipeline).
