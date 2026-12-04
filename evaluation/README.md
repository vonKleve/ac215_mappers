# Evaluation

Measures how well MAP works, in its own uv project, so the services in `backend/` and `frontend/`
don't carry evaluation-only dependencies. Both tiers are tracked in Weights & Biases.

- **Tier 1** checks the record search: for each question, which of the top K chunks hold the gold
  FHIR IDs. Code only, no LLM. Of five embedding models, `BAAI/bge-base-en-v1.5` finds the most
  (Recall@8 +0.11 over MiniLM): [Tier 1 results](../docs/milestone-3/evaluation-tier1.md).
- **Tier 2** checks MAP's answers from `/me/ask`: citations and facts in code; correctness,
  groundedness, relevance and advice with an LLM judge. On the 194 test questions, bge-base with
  20 search results answers 85.8% correctly after review:
  [test results](../docs/milestone-4/evaluation-tier2-test.md), [EV-1 results](../docs/milestone-3/evaluation-tier2.md) (dev).
- **On Vertex AI Pipelines,** Tier 1 and Tier 2 run against the cloud stack: [evaluation pipeline](../docs/milestone-4/evaluation-pipeline.md).

The question sets: `tier1.v2.jsonl` (266 questions, from templates), EV-1 (50, hand-made), and the
synthetic set (1,943 LLM-written questions with cited answers; [how it was made](../docs/milestone-3/synthetic-questions.md)).

## Layout

```text
evaluation/
├── src/map_evaluation/
│   ├── models.py     # RankedChunk (a search result), RetrievalGold (a question's gold IDs), QuestionScores
│   ├── metrics.py    # Recall@K, Precision@K, MRR@K, MAP@K, Hit@K, best possible Recall@K
│   ├── client.py     # POST /api/v1/rag/search over HTTP
│   ├── runner.py     # score each question, found and delivered; summarize
│   ├── cli.py        # run a question file against a running backend
│   ├── tracking.py   # log a run to Weights & Biases
│   ├── tier2.py      # Tier 2: ask /me/ask, score citations, facts and behavior, log to W&B
│   ├── citations.py  # Tier 2: citation validity (records and MedlinePlus links) and gold recall
│   ├── facts.py      # Tier 2: expected values, dates and list items in the answer
│   ├── judge.py      # Tier 2: LLM judge for groundedness (record and general), relevance and advice
│   ├── labels.py     # Tier 2: hand-label sheet, and agreement with the judge
│   ├── offline.py    # the backend's search, in memory, for any embedding model
│   ├── compare_embedders.py  # run Tier 1 for several embedding models
│   └── pipeline/     # Tier 1 on Vertex AI Pipelines: the steps, and `submit` to start a run
├── Dockerfile        # the image of the pipeline's steps
├── datasets/         # question sets: Tier 1 (tier1.v2.jsonl), EV-1 for Tier 2 (ev-1.jsonl), their builders, and synth/, the synthetic set's generator (synth/REFERENCE.md)
├── labels/           # hand labels that check the judge, and the audit labels of the test runs
├── results/          # saved Tier 2 runs
├── smoke/            # 5 hand-picked questions for one demo patient, not the EV-1 dataset
└── tests/
```

## Metrics

Recall@K counts gold IDs, so one history chunk can cover a whole trend. The other metrics
count chunks: a chunk is a hit when it holds at least one gold ID. MAP@K divides by
min(chunks that hold a gold ID, K).

## Question file

JSONL, one question per line (see `smoke/smoke-demo.v0.jsonl`).

```json
{"qid": "rosario-latest_value", "question": "What was my last HbA1c?", "question_type": "latest_value",
 "patient_id": "<FHIR patient ID>", "split": "dev",
 "gold": {"gold_ids": ["<FHIR ID>"], "gold_chunks": {"<chunk ID>": ["<FHIR ID>"]}}}
```

`gold_ids` come from a FHIR query, never from chunks. `gold_chunks` lists every chunk of the
patient that holds a gold ID, from the search index. Split by patient: test patients stay out of
any tuning or training.

## Tier 1 question set

`datasets/tier1.v2.jsonl`: 266 questions for the 20 patients of `synthea-boston-v2`, from templates
(latest value, trend, current medicines, current conditions, events). 14 patients are `dev`, for
tuning; 6 are `test`, for the final run only, and stay out of any tuning or training (including
fine-tuning data). The 5 demo patients keep the split of the Tier 2 set, so no patient is dev in
one tier and test in the other. `datasets/not-in-record.v2.jsonl` holds 36 questions whose answer is that the
record has none: Tier 1 has nothing to score there, so they are for Tier 2.

Social history and admin Conditions (education, employment, "medication review due", ...) are not
gold for "what conditions do I have" (decision 7); the codes are listed in `build_questions.py`.

To evaluate against it, the backend must serve all 20 patients: index them as `synthea-boston-v2`
and set `RAG_DATASET_ID=synthea-boston-v2` for `app` ([Load all 20 patients](../docs/runbooks/local.md#load-all-20-patients)).
The dev split then gives Recall@8 0.82 on 188 questions. If every metric is 0, the backend still serves the demo dataset. To rebuild the
file after a data or chunker change, run the builder with `DATABASE_URL` set, and bump the version.

## Run

With the backend and HAPI up. `/api/v1/rag/search` serves admins only, so the CLI first logs in as an admin
(`POST /api/v1/auth/login`) with the first question's patient. The admin password is the backend's
`ADMIN_PASSWORD`; pass it as `MAP_ADMIN_PASSWORD` (locally, the value in `backend/.env.local-docker`). Dev
questions by default; `--split test` is for the end.

```bash
MAP_ADMIN_PASSWORD=<value> uv run python -m map_evaluation.cli evaluation/smoke/smoke-demo.v0.jsonl --out results.json
```

On the demo stack this gives Recall@8 0.57 and no out-of-scope chunks.

For the backend on Cloud Run, pass its URL and an identity token (your account needs permission
to invoke the service):

```bash
EVAL_ID_TOKEN=$(gcloud auth print-identity-token) MAP_ADMIN_PASSWORD=<value> uv run python -m map_evaluation.cli evaluation/smoke/smoke-demo.v0.jsonl --base-url <service URL>
```

The questions are sent to the search as written. In the app, the agent writes its own search text,
so these numbers measure the search, not the agent's choice of query. Measure against the deployed
settings: the backend reports its character budget and embedding model, and the run records them.

## Track runs in Weights & Biases

Add `--wandb` to log each run. Run `wandb login` once first, with your own API key.

```bash
uv run python -m map_evaluation.cli questions.jsonl --k 5 8 12 --wandb --wandb-entity <team> --group k-sweep
```

- One W&B run per K, named `tier1-<split>-k<K>`. Runs of one experiment share a `--group`.
- Config: what the backend reports (K, dataset, embedding model, character budget), plus the split,
  the question file's SHA-256 and the git commit.
- Summary: every metric, overall and per question type, found and delivered, e.g. `trend/found.recall`.
- A `questions` table with one row per question, and two artifacts: the question file as a
  `dataset` (the run's input) and the results JSON.
- `--wandb-project` defaults to `$WANDB_PROJECT` or `map-eval`; `--wandb-entity` to `$WANDB_ENTITY`.
- Without network, set `WANDB_MODE=offline` and upload later with `wandb sync`.
- `--config KEY=VALUE` adds to the run's config; the pipeline adds its job name and the data's hashes.

## Run Tier 1 on Vertex AI Pipelines

The same Tier 1 run, against the cloud stack, as a pipeline:
1. Run the `ingestion` job.
2. Keep the questions of `tier1.v2.jsonl` whose patients `app` serves.
3. Run the evaluation and log it to W&B, in group `vertex-pipeline`.
4. Fail the run when Recall@8 on dev is under 0.7.

How to start a run: [Run the evaluation pipeline](../docs/runbooks/cloud.md#run-the-evaluation-pipeline).

## Tier 2 (answer quality)

EV-1 (`datasets/ev-1.jsonl`) holds 50 questions for the 5 demo patients. Each one has
`expected_behavior` (answer / not_in_record / decline) and `expected_facts`, on top of the Tier 1
fields. Rebuild it with `DATABASE_URL=... uv run --project backend python evaluation/datasets/build_ev1.py`.

With the demo stack up (`docker compose --profile seed up -d`), from the repo root:

```bash
# 1. Ask each dev question 3 times as the patient, and score the answers in code
uv run --env-file ../secrets/secrets.env --project evaluation python -m map_evaluation.tier2 \
    evaluation/datasets/ev-1.jsonl --out tier2.json

# 2. Judge the saved answers (GEMINI_API_KEY) and log the run to W&B (WANDB_API_KEY)
DATABASE_URL=postgresql://postgres:mysecretpassword@localhost:5433/ehr_db \
uv run --env-file ../secrets/secrets.env --project evaluation python -m map_evaluation.judge \
    tier2.json --out tier2-judged.json --wandb --name "T2-A dev"

# 3. Compare the hand labels with the judge (they label the answers of this saved run)
uv run --project evaluation python -m map_evaluation.labels agree \
    evaluation/results/t2a-dev-judged.json evaluation/labels/labels.csv
```

- The test-set runs (MiniLM, bge-base, bge-base with 20 results) have their own commands:
  [How to run](../docs/milestone-4/evaluation-tier2-test.md#how-to-run).
- `--split test` is for the final run only. `--rescore tier2.json` scores saved answers again
  after a check changes, without asking MAP.
- For Cloud Run, add `--base-url <service URL>` and `EVAL_ID_TOKEN=$(gcloud auth print-identity-token)`.
  The judge takes `--base-url` too: it then reads the cited chunks from `app`'s `POST /api/v1/rag/chunks`
  instead of Postgres, so it needs no `DATABASE_URL`.
- Tier 2 logs in as each question's patient with `MAP_PATIENT_PASSWORD` (the backend's `DEMO_PATIENT_PASSWORD`),
  and its retrieval check logs in as admin with `MAP_ADMIN_PASSWORD`. Both are in `backend/.env.local-docker` locally;
  in the cloud they are the Secret Manager secrets `demo-patient-password` and `admin-password`.
- The judge reads the cited records' chunks from Postgres and their FHIR fields from
  `data/raw/synthea-boston-v2/fhir`.
- To judge with Gemini on Vertex AI instead of the API key, pass `--judge-model google-cloud:gemini-3.8-flash`.
  It runs as your `gcloud auth application-default login`, in the project `gcloud config` sets.
- MedlinePlus: citation validity counts MedlinePlus links too; a link is valid when its page is in the
  snapshot (`backend/src/agent/medlineplus_snapshot.json`, or `MEDLINEPLUS_SNAPSHOT`, as in the
  evaluation image). The judge sorts the claims into record claims, checked against the cited records
  (groundedness, gated at 0.9 in the pipeline), and general explanations, checked against the linked
  MedlinePlus pages (`general_groundedness`: logged, not gated). An explanation that links no page
  counts as unsupported, so a run with the tool off scores near 0.

## Compare embedding models

The backend's vector table holds one embedding model at a time, so comparing models through it
would mean re-indexing the shared database for each. `compare_embedders` instead repeats the
backend's search in memory from the same `chunks.jsonl`: exact cosine distance over one patient's
chunks, top K, then the context builder's character budget. It needs no backend or database.

```bash
uv run python -m map_evaluation.compare_embedders evaluation/datasets/tier1.v2.jsonl --k 5 8 12 20 \
    --wandb --wandb-entity <team> --group embedder-sweep
```

- Models (all CPU, through fastembed like the backend): MiniLM (the local default), `BAAI/bge-small-en-v1.5`,
  `snowflake/snowflake-arctic-embed-s`, `BAAI/bge-base-en-v1.5`, `nomic-ai/nomic-embed-text-v1.5`.
  `--models` picks some. Each gets the query and document prefixes it was trained with (`offline.MODELS`).
- Chunk embeddings are cached in `evaluation/.cache/embeddings/` (git-ignored), by model and chunk texts.
- W&B runs are named `tier1-<split>-<model>-k<K>` and tagged `offline-search`; the config adds the
  prefixes and the chunk file's SHA-256.
- Checked against the backend: MiniLM offline returns the same chunks, in the same order, as
  `/api/v1/rag/search` for all 188 dev questions at K = 5, 8, 12 and 20.
- Needs the `offline` dependency group (fastembed, numpy), installed by a plain `uv sync` from the root.
- For the [Tier 1 results](../docs/milestone-3/evaluation-tier1.md), we sampled 200 dev patients of the
  [synthetic set](../docs/milestone-3/synthetic-questions.md) over `synthea-boston-1k` with `random.Random(215)`, leaving out the mini patients, and pulled
  and chunked only their bundles.

## Run the tests

```bash
uv run pytest evaluation/tests
```
