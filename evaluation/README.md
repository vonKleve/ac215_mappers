# Evaluation

Measures how well MAP works, separately from the services in `backend/` and `frontend/`,
so they don't carry evaluation-only dependencies. The method is in the team doc
("MAP Evaluation Method" and the "MS3 - Evaluation (Tier 1)" tab).

**Tier 1** checks the record search: for each question, which of the top K chunks hold the
gold FHIR IDs. Code only, no LLM.

## Layout

```text
evaluation/
├── src/map_evaluation/
│   ├── models.py     # RankedChunk (a search result), RetrievalGold (a question's gold IDs), QuestionScores
│   ├── metrics.py    # Recall@K, Precision@K, MRR@K, MAP@K, Hit@K, best possible Recall@K
│   ├── client.py     # POST /api/v1/rag/search over HTTP
│   ├── runner.py     # score each question, found and delivered; summarize
│   ├── cli.py        # run a question file against a running backend
│   └── tracking.py   # log a run to Weights & Biases
├── datasets/         # the Tier 1 question set (tier1.v2.jsonl) and the script that builds it
├── smoke/            # 5 hand-picked questions for one demo patient, not the EV-1 dataset
└── tests/
```

## Metrics

Recall@K counts gold IDs, so one history chunk can cover a whole trend. The other metrics
count chunks: a chunk is a hit when it holds at least one gold ID. MAP@K divides by
min(chunks that hold a gold ID, K).

## Question file

JSONL, one question per line (see `smoke/smoke-demo.v0.jsonl`). Provisional until EV-1 is agreed.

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
(see the builder's docstring) and set `RAG_DATASET_ID=synthea-boston-v2` for `app`. To rebuild the
file after a data or chunker change, run the builder with `DATABASE_URL` set, and bump the version.

## Run

With the backend and HAPI up. `/api/v1/rag/search` serves admins only, so the CLI first logs in as an admin
(`POST /api/v1/auth/login`, no password) with the first question's patient. Dev questions by default;
`--split test` is for the end.

```bash
uv run python -m map_evaluation.cli evaluation/smoke/smoke-demo.v0.jsonl --out results.json
```

For the backend on Cloud Run, pass its URL and an identity token (your account needs permission
to invoke the service):

```bash
EVAL_ID_TOKEN=$(gcloud auth print-identity-token) uv run python -m map_evaluation.cli evaluation/smoke/smoke-demo.v0.jsonl --base-url <service URL>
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

## Run the tests

```bash
uv run pytest evaluation/tests
```
