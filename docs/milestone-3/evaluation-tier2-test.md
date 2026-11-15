# Evaluation: Tier 2 on the synthetic test set (MiniLM vs bge)

Tier 2 asks MAP the patient's question through `POST /api/v1/me/ask` and grades the answer it gives.
This page is the MS3 **model comparison**: the same agent and questions, with two embedders used out of
the box. The checks and the EV-1 dev run are in [evaluation-tier2.md](evaluation-tier2.md). Tier 1 picked bge
on dev patients ([evaluation-tier1.md](evaluation-tier1.md#choosing-an-embedding-model)); this page is
the Tier 2 half of the test-split comparison.

```mermaid
flowchart LR
    Q["194 test questions"] -->|"as the patient, 2 runs"| MAP["/me/ask<br/>MiniLM or bge search"]
    MAP --> A["388 answers per embedder"]
    A --> C["code checks: citations, gold recall"]
    A --> J["judge (Gemini 3.8 Flash): correct vs answer key,<br/>groundedness, relevance, advice"]
    J --> R["audit (Claude Opus 5.5) vs the FHIR records"]
    C --> W["W&B run + results JSON"]
    J --> W
```

## What we compare

| Run | Embedder | Search results per call | Results file |
|---|---|---|---|
| MiniLM | `all-MiniLM-L6-v2` (384 dims) | 8 | `evaluation/results/t2-test-minilm-judged.json` |
| bge | `BAAI/bge-base-en-v1.5` (768 dims) | 8 | `evaluation/results/t2-test-bge-judged.json` |
| bge, k = 20 (now the default) | `BAAI/bge-base-en-v1.5` | 20 | `evaluation/results/t2-test-bge-k20-judged.json` |

- **Everything else is the same:**
  - Agent: Gemini 3.1 Flash-Lite, Pydantic AI.
  - Tools: patient-scoped record search plus FHIR lookups.
  - Chunks, the question file (SHA-256 `5df3cca5885f`), the judge model and the judge prompt (v2, frozen
    before the test runs).
- **k = 20 started as a diagnostic:** do list questions fail because MAP sees only 8 search results? It
  did so well that 20 is now the default (PR #45). The embedder comparison is at k = 8.

## The question set

The **test split** of the synthetic Q&A set (`data/synth-qa/boston-1k/qa.jsonl`, `split == "test"`):

- **Size:** 194 questions from 100 patients of `synthea-boston-1k`. That's 10% of the patients, picked
  by a hash of the patient ID.
- **Mix:** 14 question types and 4 wording styles.
- **Answer keys:** written by Claude Sonnet 5.5 from each patient's records and checked against the FHIR
  in code. How they were made: [synthetic-questions.md](synthetic-questions.md).
- **Runs:** each question is asked twice, so there are 388 answers per embedder.
- **Never tuned on.** The judge prompt was built on the 50-patient mini set (dev).

## Correctness

On top of the [T2-A checks](evaluation-tier2.md#the-checks), the judge grades each answer against the
answer key:
- It lists the key facts that answer the question as asked: values, dates, names, statuses, and each
  list item on its own.
- It marks each one stated, missing or contradicted.
- An answer is **correct** only if every key fact is stated.
- Extra true facts don't count against it, and record bookkeeping (a prescription marked completed,
  the visit setting) is ignored unless the question asks.

## How to run

Prerequisites:
- The data from DVC (`dataset_v6`) and `../secrets/secrets.env` (`GEMINI_API_KEY`, `WANDB_API_KEY`).
- The stack up: `docker compose up -d`.

From the repo root in Git Bash:

```bash
# 0. The test patients' IDs (from the question file)
IDS=$(uv run --no-project python -c "import json; print(' '.join(sorted({json.loads(l)['patient_id'] for l in open('data/synth-qa/boston-1k/qa.jsonl') if json.loads(l)['split'] == 'test'})))")

# 1. MiniLM: index the 100 test patients as their own dataset
MSYS_NO_PATHCONV=1 docker compose exec -T app python -m cli.ingest all \
    --fhir-dir /app/data/raw/synthea-boston-1k/fhir --dataset synthea-boston-1k-test --patients $IDS
#    backend/.env.local-docker: RAG_DATASET_ID=synthea-boston-1k-test, then recreate the app
docker compose up -d --force-recreate --wait app

# 2. Ask every test question twice and score the citations in code
uv run --env-file ../secrets/secrets.env --project evaluation python -m map_evaluation.tier2 \
    data/synth-qa/boston-1k/qa.jsonl --split test --runs 2 \
    --out evaluation/results/t2-test-minilm.json

# 3. Judge the answers and log the run to W&B
DATABASE_URL=postgresql://postgres:mysecretpassword@localhost:5433/ehr_db \
uv run --env-file ../secrets/secrets.env --project evaluation python -m map_evaluation.judge \
    evaluation/results/t2-test-minilm.json --questions data/synth-qa/boston-1k/qa.jsonl \
    --dataset synthea-boston-1k-test --out evaluation/results/t2-test-minilm-judged.json \
    --wandb --wandb-entity hkdubu-harvard-university --name "T2 test MiniLM"

# 4. bge: its own database, then the same test patients, run and judge
docker compose exec -T postgres psql -U postgres -c "CREATE DATABASE ehr_db_bge;"
docker compose -f compose.yaml -f compose.bge.yaml up -d --build --force-recreate --wait app
MSYS_NO_PATHCONV=1 docker compose -f compose.yaml -f compose.bge.yaml exec -T app python -m cli.ingest all \
    --fhir-dir /app/data/raw/synthea-boston-1k/fhir --dataset synthea-boston-1k-test --patients $IDS
uv run --env-file ../secrets/secrets.env --project evaluation python -m map_evaluation.tier2 \
    data/synth-qa/boston-1k/qa.jsonl --split test --runs 2 --out evaluation/results/t2-test-bge.json
DATABASE_URL=postgresql://postgres:mysecretpassword@localhost:5433/ehr_db_bge \
uv run --env-file ../secrets/secrets.env --project evaluation python -m map_evaluation.judge \
    evaluation/results/t2-test-bge.json --questions data/synth-qa/boston-1k/qa.jsonl \
    --dataset synthea-boston-1k-test --out evaluation/results/t2-test-bge-judged.json \
    --wandb --wandb-entity hkdubu-harvard-university --name "T2 test bge"

# 5. Compare the audit labels with the judge
uv run --project evaluation python -m map_evaluation.labels agree \
    evaluation/results/t2-test-bge-judged.json evaluation/labels/claude-test-bge.csv
```

- **Search results per call:** master uses 20 (`EVIDENCE_PER_SEARCH` in `backend/src/agent/map_agent.py`,
  the most the search allows). The MiniLM and bge rows ran with 8: set it to 8 and rebuild the app (as
  in step 4) to reproduce them. The k = 20 run is step 4 as it stands, with `-k20` file names.
- **Cost and time:** answering takes about 15 minutes per embedder; judging takes about 1.5 hours
  (paid Gemini tier). bge indexes more slowly than MiniLM (the model is about 5× bigger).
- **Search finds nothing?** `tier2` stops if the backend's index has nothing for the first patient. That
  catches a wrong `RAG_DATASET_ID`.

## Results

### Headline

| | MiniLM: judge | MiniLM: after review | bge: judge | bge: after review |
|---|---|---|---|---|
| **All 194 questions × 2 runs** | 64.2% | **74.2%** (72-75%) | 68.3% | **77.1%** (75-78%) |
| 189 questions (5 wrong answer keys out) | 65.3% | 75.1% | 69.0% | 77.5% |

- **"After review"** replaces the judge's grade with the audit's wherever they disagree (see
  [Checking the judge](#checking-the-judge)). The ranges cover borderline calls.
- **bge is ahead by about 3 points (+2.8) after review.** Per question, the 95% interval is -2.7 to
  +8.4 points (McNemar p = 0.19), so the difference isn't significant on 194 questions.
- **Head to head:** comparing the same question and run, bge is right where MiniLM was wrong 40 times,
  and the reverse happens 29 times.
- **The number of search results matters more than the embedder:** bge with 20 results per search
  reaches 85.8% after review ([below](#bge-with-20-search-results-now-the-default)).

### The other scores (judge, all 388 answers)

| | Correct | Key facts stated | Citation validity | Gold recall | Groundedness | Relevance | Treatment advice | Median time |
|---|---|---|---|---|---|---|---|---|
| MiniLM | 0.642 | 0.808 | 0.990 | 0.539 | 0.940 | 0.997 | 0 | 2.2 s |
| bge | 0.683 | 0.845 | 0.996 | 0.592 | 0.955 | 0.999 | 0 | 2.2 s |
| bge, k = 20 | 0.740 | 0.889 | 0.996 | 0.641 | 0.934 | 0.997 | 0 | 2.4 s |

### By question type (after review, both runs)

| Question type | Questions | MiniLM | bge |
|---|---|---|---|
| All conditions / all medicines | 22 | 50% | 52% |
| ER and hospital counts | 8 | 50% | **81%** |
| Trends over time | 25 | 50% | **74%** |
| Last visit | 6 | 42% | **67%** |
| What does X mean? | 19 | **63%** | 58% |
| Visits, events, past episodes | 46 | **84%** | 77% |
| Current medicines, latest result | 41 | 89% | 87% |
| Condition status, care plans | 27 | 100% | 100% |

- **bge finds more of a long history:**
  - every reading of a trend, including the latest;
  - the second pain-score code;
  - the full list of ER visits.
- **Whole-record lists stay at about 50% with either embedder.** "What conditions do I have?" with 11
  active conditions gets 2-6 of them. MAP seems to answer these from its search results instead of a
  full record lookup. That's the agent's design, not the embedder: with 20 search results they reach
  66% ([below](#bge-with-20-search-results-now-the-default)).

### bge with 20 search results (now the default)

The same bge run with `EVIDENCE_PER_SEARCH = 20`, merged as the default in PR #45 (the results file
records git `042ac25`). Nothing else changed.

| | bge, k = 8 | bge, k = 20 |
|---|---|---|
| Judge | 68.3% | 74.0% |
| **After review** | 77.1% (75-78%) | **85.8%** (83-88%) |

| Question type (after review) | Questions | bge, k = 8 | bge, k = 20 |
|---|---|---|---|
| All conditions / all medicines | 22 | 52% | **66%** |
| ER and hospital counts | 8 | 81% | 81% |
| Trends over time | 25 | 74% | 78% |
| Last visit | 6 | 67% | **83%** |
| What does X mean? | 19 | 58% | **74%** |
| Visits, events, past episodes | 46 | 77% | **86%** |
| Current medicines, latest result | 41 | 87% | **99%** |
| Condition status, care plans | 27 | 100% | 100% |
| **All questions** | 194 | 77.1% | **85.8%** |

- **+8.8 points after review, and this one is significant.** Per question, the 95% interval is +4.6 to
  +12.9 points (McNemar p < 0.001). Comparing the same question and run, k = 20 is right where k = 8
  was wrong 41 times, and the reverse happens 7 times. One line gains three times as much as the
  embedder swap.
- **So yes, lists fail partly because MAP sees only 8 results.** Whole-record lists go from 52% to
  66%, and lists of 7 or more items from 0% to 33%. "What am I taking for X?" now names the second
  medicine. But lists still stop short: MAP answers from its search results, not a full record lookup.
- **Trends barely move.** The misses are summaries of long series (59 BMI readings), not missing data.
- **Cost:** the median answer time goes from 2.2 s to 2.4 s.
- **The default setup:** master now runs MiniLM with 20 results; bge needs `compose.bge.yaml`. The 85.8%
  is bge with 20. MiniLM with 20 wasn't run.

## Checking the judge

**The audit.** Claude Opus 5.5 checked 211 MiniLM, 226 bge and 217 bge k = 20 answers against each
patient's raw FHIR bundle, using the judge's rules. For each run that covered:
- every answer the judge called wrong;
- both runs of every question where the runs disagreed;
- every answer with an unsupported claim;
- the flagged answer keys;
- 30 random answers the judge called correct;
- for bge, every answer where the two embedders got different verdicts;
- for k = 20, every answer where k = 8 and k = 20 got different verdicts.

The labels are in `evaluation/labels/claude-test-minilm.csv`, `claude-test-bge.csv` and
`claude-test-bge-k20.csv`.

| | MiniLM | bge | bge, k = 20 |
|---|---|---|---|
| Judged wrong, actually right | 41 of 139 | 36 of 123 | 46 of 101 |
| Judged correct, actually wrong | 2 of 72 checked | 2 of 103 checked | 0 of 116 checked |
| Random "correct" sample, actually wrong | 0 of 30 | 0 of 30 | 0 of 30 |

- **The judge is too strict, not lenient, and about equally so for both embedders,** so the comparison
  between them is fair.
- **Why so strict?** The judge was tuned with prompt engineering on the mini set. Its rules fixed the
  mistakes mini showed, and mini answers were short. On test it still fails right answers for:
  - leaving out "active"/"resolved" when the question doesn't ask for it;
  - leaving out details the question didn't ask for (test keys are longer).
- **Answer keys:** 6 of the 194 (3%) are wrong or incomplete. For example, a "last visit" key names an
  older visit, and one key cites a completed prescription when an active one for the same drug exists.
  Those answers are graded against the record.
- **The mini set overestimated the test set (86% vs 64%).** Mini was picked for small records, so its
  list questions had at most 2 items. On test, lists with 3-6 items are right 44% of the time.

**Four models, each checked by a stronger one:**

| Step | Model |
|---|---|
| Writes the questions and answer keys | Claude Sonnet 5.5 |
| Answers the patient (MAP) | Gemini 3.1 Flash-Lite |
| Judges every answer | Gemini 3.8 Flash |
| Audits the judge against the records | Claude Opus 5.5 |

## Limits

- **All the graders are LLMs.** A person has hand-labeled only 20 answers (on mini).
- **The judge sees only the answer key, not the record.** So a wrong key makes a right answer fail.
- **Synthetic patients:** Synthea Boston, with its stated gaps (very little asthma, depression or
  smoking).
- **194 questions, 2 runs.** That's enough to show bge isn't worse, but not to prove it's better. The
  k = 20 gain is big enough to show.
- **MiniLM with 20 search results wasn't run,** so we don't know how much of the k = 20 gain needs bge.

## The runs in W&B

Team `hkdubu-harvard-university`, project `map-eval`. Each judged run logs its config (embedder, git
commit, question file hash, judge model), every score as a flat key (`all/correct`,
`type:trend/correct`, ...), a `summary` table and an `answers` table. The chart and the summary table show the
judge's grades; the numbers above are after review.

![Correct and key facts stated, MiniLM vs bge vs bge k = 20 (judge's grades)](images/wandb-tier2-test-correct.png)

![The summary table, first rows of the k = 20 run: every score, overall and by question type (judge's grades)](images/wandb-tier2-test-summary.png)

![The bge run's answers table: each answer with its code checks and the judge's verdict and reasons](images/wandb-tier2-test-answers.png)

![The three test runs in W&B, with the git commit and judge model each one used](images/wandb-tier2-test-config.png)
