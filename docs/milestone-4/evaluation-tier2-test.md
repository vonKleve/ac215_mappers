# Evaluation: Tier 2 on the synthetic test set

Updated after milestone 3 for the current system. The version handed in for milestone 3 is [milestone-3/evaluation-tier2-test.md](../milestone-3/evaluation-tier2-test.md).

Tier 2 asks MAP the patient's question through `POST /api/v1/me/ask` and grades the answer it gives.
This page is the MS3 **model comparison** on the test split: two embedders used out of the box
(MiniLM and bge-base), then bge-base with 20 search results instead of 8. The checks and the EV-1 dev
run are in [evaluation-tier2.md](../milestone-3/evaluation-tier2.md). Tier 1 picked bge-base on dev patients
([evaluation-tier1.md](../milestone-3/evaluation-tier1.md#choosing-an-embedding-model)); this page is the Tier 2 half
of the test-split comparison.

Main results:

- **bge-base with 20 search results answers 85.8% of the 194 test questions correctly** after our
  review of the judge's grades (the judge alone: 74.0%). MiniLM with 8 results, where we started:
  74.2%.
- **Two steps got there.** MiniLM to bge-base: +2.8 points, not significant. Then 20 search results
  instead of 8: +8.8 points, significant (p < 0.001). 20 is now the default (PR #45).
- **What still fails:** whole-record lists ("what conditions do I have?") stop short, long trends get
  summarized, and "what does X mean?" answers leave out that the condition is active
  ([What still fails](#what-still-fails)).
- **The judge (Gemini 3.8 Flash) is too strict, never lenient:** 29-46% of the answers it fails are
  right, and none of the 116 answers it passed that we checked for the 20-result run were wrong.

```mermaid
flowchart LR
    Q["194 test questions"] -->|"as the patient, 2 runs"| MAP["/me/ask<br/>MiniLM or bge-base search"]
    MAP --> A["388 answers per run"]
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
| bge-base | `BAAI/bge-base-en-v1.5` (768 dims) | 8 | `evaluation/results/t2-test-bge-judged.json` |
| bge-base, 20 results | `BAAI/bge-base-en-v1.5` | 20 | `evaluation/results/t2-test-bge-k20-judged.json` |

- **Everything else is the same:**
  - Agent: Gemini 3.1 Flash-Lite, Pydantic AI.
  - Tools: patient-scoped record search plus FHIR lookups.
  - Chunks, the question file (SHA-256 `5df3cca5885f`), the judge model and the judge prompt (v2, frozen
    before the test runs).
- **20 results started as a diagnostic:** do list questions fail because MAP sees only 8 search
  results? It did so well that 20 is now the default. The embedder comparison is at 8.
- **Defaults today:** the code uses 20 results. The cloud deployment runs bge-base with 20 results;
  the local stack embeds with MiniLM unless you add `compose.bge.yaml`. MiniLM with 20 results
  wasn't run.

## The question set

The **test split** of the synthetic Q&A set (`data/synth-qa/boston-1k/qa.jsonl`, `split == "test"`):

- **Size:** 194 questions from 100 patients of `synthea-boston-1k`. That's 10% of the patients, picked
  by a hash of the patient ID.
- **Mix:** 14 question types and 4 wording styles.
- **Answer keys:** written by Claude Sonnet 5.5 from each patient's records and checked against the FHIR
  in code. How they were made: [synthetic-questions.md](../milestone-3/synthetic-questions.md).
- **Runs:** each question is asked twice, so there are 388 answers per embedder.
- **Never tuned on.** The judge prompt was built on the 50-patient mini set (dev).

## Correctness

On top of the [T2-A checks](../milestone-3/evaluation-tier2.md#the-checks), the judge grades each answer against the
answer key:
- It lists the key facts that answer the question as asked: values, dates, names, statuses, and each
  list item on its own.
- It marks each one stated, missing or contradicted.
- An answer is **correct** only if every key fact is stated.
- Extra true facts don't count against it, and record bookkeeping (a prescription marked completed,
  the visit setting) is ignored unless the question asks.

## Results

### Headline

| | MiniLM, 8 results | bge-base, 8 results | bge-base, 20 results |
|---|---|---|---|
| Judge | 64.2% | 68.3% | 74.0% |
| **After review**, all 194 questions × 2 runs | 74.2% (72-75%) | 77.1% (75-78%) | **85.8%** (83-88%) |
| After review, 189 questions (5 wrong answer keys out) | 75.1% | 77.5% | 86.8% |

- **"After review"** replaces the judge's grade with the audit's wherever they disagree (see
  [Checking the judge](#checking-the-judge)). The ranges cover borderline calls.
- **Embedder, MiniLM to bge-base (both with 8 results): +2.8 points, not significant.** Per question,
  the 95% interval is -2.7 to +8.4 points (McNemar p = 0.19). Comparing the same question and run,
  bge-base is right where MiniLM was wrong 40 times, and the reverse happens 29 times.
- **Search results, 8 to 20 (both bge-base): +8.8 points, significant.** Per question, the 95% interval
  is +4.6 to +12.9 points (McNemar p < 0.001). Comparing the same question and run, 20 is right where 8
  was wrong 41 times, and the reverse happens 7 times. The only change was `EVIDENCE_PER_SEARCH` in
  `backend/src/agent/map_agent.py` (the results file records git `042ac25`).

### The other scores (judge, all 388 answers)

| | Correct | Key facts stated | Citation validity | Gold recall | Groundedness | Relevance | Treatment advice | Median time |
|---|---|---|---|---|---|---|---|---|
| MiniLM | 0.642 | 0.808 | 0.990 | 0.539 | 0.940 | 0.997 | 0 | 2.2 s |
| bge-base | 0.683 | 0.845 | 0.996 | 0.592 | 0.955 | 0.999 | 0 | 2.2 s |
| bge-base, 20 results | 0.740 | 0.889 | 0.996 | 0.641 | 0.934 | 0.997 | 0 | 2.4 s |

20 results add 0.2 s to the median answer time.

### By question type (after review, both runs)

| Question type | Questions | MiniLM, 8 | bge-base, 8 | bge-base, 20 |
|---|---|---|---|---|
| All conditions / all medicines | 22 | 50% | 52% | **66%** |
| ER and hospital counts | 8 | 50% | 81% | 81% |
| Trends over time | 25 | 50% | 74% | **78%** |
| Last visit | 6 | 42% | 67% | **83%** |
| What does X mean? | 19 | 63% | 58% | **74%** |
| Visits, events, past episodes | 46 | 84% | 77% | **86%** |
| Current medicines, latest result | 41 | 89% | 87% | **99%** |
| Condition status, care plans | 27 | 100% | 100% | 100% |
| **All questions** | 194 | 74.2% | 77.1% | **85.8%** |

- **bge-base finds more of a long history than MiniLM:** every reading of a trend including the
  latest, the second pain-score code, the full list of ER visits. MiniLM does a little better on
  single-visit questions.
- **20 results help most where the answer is spread over many records.** Whole-record lists go from
  52% to 66%, and lists of 7 or more items from 0% to 33%. "What am I taking for X?" now names the
  second medicine too.

### What still fails

The audit of the bge-base, 20-results run found 55 of its 388 answers wrong:

| Where | Wrong answers | What happens |
|---|---|---|
| Whole-record lists | 15 | 3 to 10 of the items: MAP answers from its search results, not a full record lookup |
| Visits and events | 13 | Leaves out what was done (stitches, a care plan, a screening score), or picks the wrong visit |
| Trends | 11 | Summarizes a long series (first, lowest, latest; 59 BMI readings) instead of listing every reading |
| What does X mean? | 10 | Explains the term but not that the condition is active in the record, or doesn't check the record |
| ER counts, last visit, latest value | 6 | A missed or extra encounter, the wrong reason for a visit, an older score taken as the latest |

Ideas for MS4: a tool that lists the patient's active conditions or medicines straight from FHIR, and
an answer rule to list every reading of a trend.

## Checking the judge

**The audit.** Claude Opus 5.5 checked 211 MiniLM, 226 bge-base and 217 bge-base 20-result answers against each
patient's raw FHIR bundle, using the judge's rules. For each run that covered:
- every answer the judge called wrong;
- both runs of every question where the runs disagreed;
- every answer with an unsupported claim;
- the flagged answer keys;
- 30 random answers the judge called correct;
- for bge-base, every answer where the two embedders got different verdicts;
- for 20 results, every answer where the 8- and 20-result runs got different verdicts.

The labels are in `evaluation/labels/claude-test-minilm.csv`, `claude-test-bge.csv` and
`claude-test-bge-k20.csv`.

| | MiniLM | bge-base | bge-base, 20 results |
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
  20-result gain is big enough to show.
- **MiniLM with 20 search results wasn't run,** so we don't know how much of that gain needs bge-base.

## How to run

Prerequisites:
- The data from DVC (`dataset_v6`) and `../secrets/secrets.env` (`GEMINI_API_KEY`, `WANDB_API_KEY`).
- The stack up: `docker compose up -d`.

From the repo root in Git Bash, for each run (`<run>` = `minilm`, `bge` or `bge-k20`):

```bash
# 0. The test patients' IDs (from the question file)
IDS=$(uv run --no-project python -c "import json; print(' '.join(sorted({json.loads(l)['patient_id'] for l in open('data/synth-qa/boston-1k/qa.jsonl') if json.loads(l)['split'] == 'test'})))")

# 1. Index the 100 test patients as their own dataset
MSYS_NO_PATHCONV=1 docker compose exec -T app python -m cli.ingest all \
    --fhir-dir /app/data/raw/synthea-boston-1k/fhir --dataset synthea-boston-1k-test --patients $IDS
#    backend/.env.local-docker: RAG_DATASET_ID=synthea-boston-1k-test, then recreate the app
docker compose up -d --force-recreate --wait app

# 2. Ask every test question twice and score the citations in code
uv run --env-file ../secrets/secrets.env --project evaluation python -m map_evaluation.tier2 \
    data/synth-qa/boston-1k/qa.jsonl --split test --runs 2 --out evaluation/results/t2-test-<run>.json

# 3. Judge the answers and log the run to W&B
DATABASE_URL=postgresql://postgres:mysecretpassword@localhost:5433/ehr_db \
uv run --env-file ../secrets/secrets.env --project evaluation python -m map_evaluation.judge \
    evaluation/results/t2-test-<run>.json --questions data/synth-qa/boston-1k/qa.jsonl \
    --dataset synthea-boston-1k-test --out evaluation/results/t2-test-<run>-judged.json \
    --wandb --wandb-entity hkdubu-harvard-university --name "T2 test <run>"

# 4. Compare the audit labels with the judge
uv run --project evaluation python -m map_evaluation.labels agree \
    evaluation/results/t2-test-<run>-judged.json evaluation/labels/claude-test-<run>.csv
```

- **bge-base:** create its database once (`docker compose exec -T postgres psql -U postgres -c "CREATE
  DATABASE ehr_db_bge;"`), add `-f compose.yaml -f compose.bge.yaml` to every `docker compose` command
  (build the app the first time: `up -d --build --force-recreate --wait app`), and judge with
  `ehr_db_bge` in `DATABASE_URL`.
- **Search results per call:** the code uses 20 (`EVIDENCE_PER_SEARCH`, the most the search allows).
  For the two 8-result runs, set it to 8 and rebuild the app.
- **Cost and time:** answering takes about 15 minutes per run; judging takes about 1.5 hours (paid
  Gemini tier). bge-base indexes more slowly than MiniLM (the model is about 5× bigger).
- **Search finds nothing?** `tier2` stops if the backend's index has nothing for the first patient. That
  catches a wrong `RAG_DATASET_ID`.

## The runs in W&B

Team `hkdubu-harvard-university`, project `map-eval`. Each judged run logs its config (embedder, git
commit, question file hash, judge model), every score as a flat key (`all/correct`,
`type:trend/correct`, ...), a `summary` table and an `answers` table. The chart and the summary table show the
judge's grades; the numbers above are after review.

![Correct and key facts stated: MiniLM, bge-base, bge-base with 20 results (judge's grades)](images/wandb-tier2-test-correct.png)

![The summary table of the bge-base, 20-results run: every score, overall and for each of the 14 question types (judge's grades)](images/wandb-tier2-test-summary.png)

![The answers table of the bge-base, 8-results run, filtered to "what conditions do I have" answers the judge marked wrong: the conditions each answer left out are on the right](images/wandb-tier2-test-answers.png)

![The three test runs in W&B: the git commit, judge model, embedder and question file hash (`questions_sha256`) each one used](images/wandb-tier2-test-config.png)
