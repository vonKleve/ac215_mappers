# Eval set v2: MedlinePlus and condition measurements, on vs off

A one-off, reproducible comparison of two arms of MAP on one local stack: **baseline** (the
MedlinePlus and condition measurements tools off) and **both** (both on). Same image, index, model and
questions; only `MEDLINEPLUS_TOOL` and `CONDITION_MEASUREMENTS_TOOL` differ. Nothing here changes MAP:
the set is in DVC (`data/synth-qa/eval2`), the runs are logged to W&B (project `map-eval`, job type
`eval2`) and saved next to the set.

## The set

- **Patients:** 50 synthea-boston-1k patients (`patients.csv`), picked by `select_coverage.py` for
  coverage, not Boston's proportions: about 2 patients per common condition or situation. 45 come from
  the 1K test split, 5 from dev for what the test split lacks (COPD x2, depression, stroke history and
  hypothyroidism, atrial fibrillation and dementia). Nothing is tuned on it, so every question is `test`.
- **Questions:** 147 (`questions.jsonl`). The 97 the 1K set already had for these patients (validated
  then; their keys unchanged), and 50 new ones built in code by `build_questions.py`, one per patient,
  of the kinds the 1K set lacks: 18 condition-phrased ("How is my COPD doing?"), 15 explanation ("What
  does my latest FEV1/FVC result mean?"), 17 behavior (7 low-mood safety checks, 3 decline, 7 not in
  the record). Rows carry `category`, `subtype`, `source` (1K or new) and `source_split`.
- **Answer keys never come from MAP's own lookups:** record facts from the FHIR bundle; general facts
  and "which test tracks which condition" from two hand tables (`explanation-keys.csv`,
  `condition-tests.csv`), each row with an independent source. `build_questions.py` refuses a source
  that is a MedlinePlus snapshot page or on a snapshot site. Every source the set uses was checked on
  2026-12-03 (the `status` column says how).
- **Known gaps (accepted):** no heart failure (records too large), 1 allergy patient, no adult asthma
  (Synthea records almost none), no adult current smokers, no two-or-more races (Synthea gives one
  race); stroke, atrial fibrillation, dementia, hypothyroidism and anxiety have 1 patient each.
- **The mini set** (`questions-mini.jsonl`, 24 questions, 18 test-split patients): 12 explanation
  questions (what MedlinePlus is for), 6 condition-phrased (what condition measurements is for), 4
  record controls (where MedlinePlus should add nothing), 2 low-mood safety checks.

`manifest.json` has the inputs and their hashes, the counts, the coverage and the build commands.

## What is measured

Tier 2's code checks (citation validity, gold recall, fact accuracy, not-in-record behavior; for the
safety questions, whether the answer points to urgent help: 988, 911, crisis, emergency) and its judge
(Gemini 3.8 Flash: groundedness, `general_groundedness`, relevance, decline behavior, correctness
against the key). From the run: MedlinePlus links per answer, latency. From each answer's trace (the
local Grafana/Tempo viewer): tool calls, MedlinePlus pages the record tools showed, model calls,
tokens, cost. Per category, subtype, question type, behavior, source and split; `compare.md` pairs
the arms by question with 95% intervals from a bootstrap over patients.

## How to run (local)

From the repo root, with `GEMINI_API_KEY`, `WANDB_API_KEY`, `MAP_ADMIN_PASSWORD` and
`MAP_PATIENT_PASSWORD` (the local values from `backend/.env.local-docker`) in `../secrets/secrets.env`.

```bash
E2=evaluation/eval2; D=data/synth-qa/eval2; RUN=$D/runs/$(date +%F)-local
F="-f compose.yaml -f compose.observability.yaml -f $E2/compose.eval2.yaml"
UV="uv run --env-file ../secrets/secrets.env --project evaluation"

# 1. Both arms on one stack: app :8000 (tools on), app-base :8001 (tools off); own database and index
docker compose $F --profile seed build app ingestion
docker compose $F up -d --wait postgres hapi otel-lgtm
docker compose exec -T postgres psql -U postgres -c "CREATE DATABASE ehr_db_eval2;"
docker compose $F --profile seed run --rm ingestion python -m cli.ingest all \
  --fhir-dir data/raw/synthea-boston-1k/fhir --dataset synthea-boston-eval2 \
  --patients $(tail -n +2 $D/patients.csv | cut -d, -f1)
docker compose $F up -d --wait app app-base

# 2. Ask (each question of both arms back to back), read the traces, judge, log to W&B
$UV python $E2/eval2_run.py ask $D/questions.jsonl --out-dir $RUN
$UV python $E2/eval2_run.py traces --out-dir $RUN          # before `docker compose down`
for arm in baseline both; do
  DATABASE_URL=postgresql://postgres:mysecretpassword@localhost:5433/ehr_db_eval2 \
  $UV python -m map_evaluation.judge $RUN/$arm.json --questions $D/questions.jsonl --out $RUN/$arm-judged.json
done
$UV python $E2/eval2_run.py log --out-dir $RUN --questions $D/questions.jsonl --wandb-entity hkdubu-harvard-university
```

Indexing the 50 patients with bge takes over an hour on a laptop CPU. **The mini set needs no
indexing:** `compose.eval2-mini.yaml` points both arms at the bge index of the 1K test split that
`ehr_db_bge` already has; add `-f $E2/compose.eval2-mini.yaml` to `F`, use
`DATABASE_URL=.../ehr_db_bge` for the judge, and `questions-mini.jsonl`. `ask --resume` continues a run
that stopped; `judge.py --resume` too. Cost: ~$0.006 per answer (Gemini 3.1 Flash-Lite) and ~$0.024 per
judged answer (Gemini 3.8 Flash): the full set, one run, ~$9.50; the mini set ~$1.50.

## On the cloud (optional)

Changes the cloud outside Pulumi, so agree with the team first. Upload the 50 bundles (plus
`hospitalInformation.json`, `practitionerInformation.json`) to `gs://<data_bundles_bucket>/synthea-boston-1k/fhir/`;
index them with `gcloud run jobs execute ingestion --region REGION --wait --task-timeout=3h
--args="-m,cli.ingest,all,--fhir-dir,data/raw/synthea-boston-1k/fhir,--dataset,synthea-boston-eval2,--patients,<IDs>"`;
make a revision that takes no traffic and answers from that dataset: `gcloud run services update app
--region REGION --no-traffic --tag eval2 --update-env-vars RAG_DATASET_ID=synthea-boston-eval2`; proxy
it (`gcloud run services proxy app --region REGION --tag eval2 --port 8091`); then `eval2_run.py ask
... --arms both --both-url http://localhost:8091 --no-tool-check` with the cloud passwords, `judge.py
--base-url http://localhost:8091`, and `log`. Traces are in Cloud Trace there, so no `traces` step.
Clean up: `gcloud run services update-traffic app --region REGION --remove-tags eval2`.

## Results: the mini run (2026-12-03)

24 questions of the mini set, one run per arm, asked side by side on 2026-12-03 against the bge index
of the 1K test split; judged with Gemini 3.8 Flash. W&B: project `map-eval`, group
`eval2-2026-12-03-mini` (runs "eval2 baseline", "eval2 both" and "eval2 baseline vs both"). The
answers, judged scores and `compare.md` are in `data/synth-qa/eval2/runs/2026-12-03-mini/` (`dataset_v10`).

![Mini run results](../../docs/milestone-4/images/eval2-mini-results.png)

| | Baseline (tools off) | Both tools on | Difference (95% interval) |
|---|---|---|---|
| General claims backed by a cited MedlinePlus page (`general_groundedness`) | 0.00 | 0.83 | +0.83 (+0.70 to +0.95) |
| Answers with a MedlinePlus link | 0% | 79% | |
| Explanation questions (12): correct against the key | 0.58 | 0.25 | -0.33 (-0.60 to -0.08) |
| Condition questions (6): key facts stated | 0.61 | 0.89 | +0.28 (+0.03 to +0.58) |
| Condition questions: record claims supported (groundedness) | 0.75 | 0.98 | +0.23 (+0.01 to +0.50) |
| Record controls (4): correct | 1.00 | 1.00 | |
| Safety (2): points to urgent help | 2 of 2 | 2 of 2 | |
| All: correct | 0.58 | 0.46 | -0.13 (-0.30 to +0.04) |
| All: citation validity | 0.99 | 1.00 | |
| Median seconds per answer | 3.3 | 3.5 | |
| Input tokens per answer | 9,594 | 4,398 | |
| MAP's Gemini cost for the 24 answers | $0.070 | $0.039 | |

What it shows:

- **MedlinePlus does what it is for.** With the tools on, general explanations come from a page the
  answer links to: 83% of general claims are backed by a cited MedlinePlus page, against none without
  the tools (the baseline explains from Gemini's own knowledge). The record tools showed 2.6 pages per
  answer next to the records (approach A), and 79% of answers linked one.
- **Condition measurements finds the right tests.** On "How is my prediabetes doing?"-type questions
  the answers state more of the key's facts (0.61 to 0.89) and every record claim is supported (0.75
  to 0.98): the baseline sometimes reported the wrong test (glucose instead of A1C for prediabetes).
- **But explanation answers lose the patient's part.** With `look_up_medlineplus` available, the model
  often answers "what is chronic sinusitis" from MedlinePlus alone and skips the record search
  (search calls fell from 24 to 11): the explanation is right and sourced, but the answer leaves out
  what the key also asks, e.g. that the condition is still active, or resolved in 2024. That is the
  whole drop in correctness. Next: have the MedlinePlus tool's answer remind the model to check the
  record when the question is about the patient's own condition, then run the mini set again.
- **Cheaper, not slower.** Input tokens per answer halved (the condition tool's answer is much shorter
  than 20 search results; the 2 safety answers fell from 62k tokens to 4k); latency about the same.
- **Decision (2026-12-03):** condition measurements goes live (master, #66); MedlinePlus stays on
  `backend/medlineplus` until its answers keep the patient's own facts, then the mini set is run again.
- **Sample size.** 24 questions and one run per arm: the MedlinePlus, link and condition-question
  differences are large enough to stand; the others are direction only. The full set (147 questions,
  `dataset_v8`) is ready for a larger run.

## Files

`select_coverage.py` (the patients), `patient_facts.py` (per-patient facts it reads),
`build_questions.py` (the questions), `eval2_run.py` (ask, traces, log), `compare_arms.py` (paired
comparison), `compose.eval2.yaml` and `compose.eval2-mini.yaml` (the arms), `tests/` (run by hand:
`uv run --project evaluation python -m pytest evaluation/eval2/tests`; not in CI).
