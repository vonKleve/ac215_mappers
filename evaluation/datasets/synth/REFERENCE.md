# Synthetic patient Q&A: technical reference

For an overview with the results, read [docs/milestone-3/synthetic-questions.md](../../../docs/milestone-3/synthetic-questions.md).
This file is the reference: how to run each step, every rule and check, and the output format.

LLM-generated patient questions with cited reference answers, for evaluating MAP at scale: which
embedder (and chunker) finds the right records (Tier 1), and how good MAP's answers are (Tier 2).
It sits beside the hand-curated sets (EV-1 and the questions added to it), which stay the
benchmark. Target: 1,000 patients × 2 questions = 2,000 pairs. Released set: 1,943 pairs over
`synthea-boston-1k`, plus a 50-patient mini set (dev patients only; see [Getting the data](#getting-the-data)).

Each row is a question a patient would type about their own record, an ideal answer that cites a
record for every fact, and the gold: the FHIR IDs of the records that answer it (`gold_ids`) and
every search-index chunk that holds one of them (`gold_chunks`).

**Where the gold comes from.** The LLM writes the question and answer and chooses what to cite; the
cited records become the gold. Code then checks that every citation is a real record of this
patient that was in the seed, and that dates and values in the answer appear in a cited record. The
LLM can't invent a record or a number this way, but it can cite the wrong real one (an older
reading called "the latest"); the human review measures how often.

## Pipeline

Only step 2 calls an LLM. Steps 1, 3 and 4 give the same result every run.

1. **Seeds** (`build_seeds.py`): picks 2 seeds per patient and gathers their records, as the search
   index's chunk text. Writes `seeds.jsonl` and a measurement-map gap report.
2. **Generate** (`generate.py` + `prompt.md`): one Claude call per seed returns one question of the
   requested type and its cited answer. Resumable: a rerun skips seeds already done.
3. **Check** (`assemble.py`): rejects or flags answers, writes EV-1-format rows, and lists the seeds
   to generate once more (`--redo`). Then assemble again.
4. **Verify** (`verify_fhir.py`): checks the kept pairs against each patient's whole raw FHIR
   record, which the seeds only sample: every citation is a real record of the right type, "latest"
   and trend answers cite the newest reading, "last visit" answers the newest visit. Real errors go
   in the run's exclude file (`assemble.py --exclude`).
5. **Review** (`review.py`, optional): one HTML page to read pairs against their records and mark
   them OK, Problem or Unsure.

## Setup (once)

1. **API key.** In the Claude Console (platform.claude.com), Settings → API keys → Create key,
   and add a few dollars of credit. The key is shown once. Add it to `../secrets/secrets.env`
   (outside the repo, next to `GEMINI_API_KEY`):

   ```
   ANTHROPIC_API_KEY=sk-ant-...
   ```

2. **uv.** The steps run with [uv](https://docs.astral.sh/uv/), outside the repo's workspace
   (`--no-project`), so nothing is installed into it and `uv.lock` doesn't change;
   `--with anthropic` adds the SDK for the generate step only. If Git Bash can't find `uv`:

   ```bash
   export PATH="$HOME/.local/bin:$PATH"   # where uv's installer puts uv.exe
   uv --version || { powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex" && uv --version; }
   ```

**Amazon Bedrock instead** (AWS credentials in the environment): add `--provider bedrock` to
`generate.py` and use `--with "anthropic[bedrock]"`. `claude-sonnet-5-5` becomes the US inference
profile `us.anthropic.claude-sonnet-5-5` (the same `us.anthropic.` prefix for any model). Enable the model in the Bedrock console first. Anthropic
models on Bedrock are billed through AWS Marketplace, so check that your AWS credits cover
Marketplace charges. If Bedrock rejects the JSON schema, add `--no-schema`.

## Run

From the repo root, in Git Bash:

```bash
export PATH="$HOME/.local/bin:$PATH" PYTHONUTF8=1   # uv; UTF-8 output in Git Bash
DATASET=synthea-boston-v1             # reads data/raw/$DATASET/fhir and data/processed/$DATASET/chunks.jsonl
RUN=data/processed/synth-qa/part1     # this run's outputs (gitignored)
S=evaluation/datasets/synth
PY="uv run --no-project --python 3.14"
API="$PY --env-file ../secrets/secrets.env --with anthropic"

# 1. Seeds (Part 1: 20 patients; leave out --patients-file for every patient)
$PY python $S/build_seeds.py --dataset $DATASET --patients-file $S/part1-patients.txt --out $RUN/seeds.jsonl

# 2. Generate (Claude Sonnet 5.5 by default): dry run first (first prompt + cost estimate), then for real
$API python $S/generate.py --seeds $RUN/seeds.jsonl --out $RUN/gen-sonnet.jsonl --dry-run
$API python $S/generate.py --seeds $RUN/seeds.jsonl --out $RUN/gen-sonnet.jsonl

# 3. Check, one more attempt for rejected or flagged answers, check again
$PY python $S/assemble.py --seeds $RUN/seeds.jsonl --generations $RUN/gen-sonnet.jsonl --out $RUN/qa-sonnet.jsonl
$API python $S/generate.py --seeds $RUN/seeds.jsonl --out $RUN/gen-sonnet.jsonl --redo $RUN/qa-sonnet.redo.txt
$PY python $S/assemble.py --seeds $RUN/seeds.jsonl --generations $RUN/gen-sonnet.jsonl --out $RUN/qa-sonnet.jsonl

# 4. Check against the whole record; put real errors in $RUN/qa-sonnet.exclude.txt and assemble again with --exclude
$PY python $S/verify_fhir.py --seeds $RUN/seeds.jsonl --qa $RUN/qa-sonnet.jsonl

# 5. Review page (open in a browser; --sample 100 for a large run)
$PY python $S/review.py --seeds $RUN/seeds.jsonl --qa $RUN/qa-sonnet.jsonl --out $RUN/review-sonnet.html
```

For another model, add `--model claude-haiku-5-5` (for example) and name its files `gen-haiku`,
`qa-haiku`, `review-haiku`. Other `generate.py` options: `--limit N`, `--only <seed IDs>`, `--workers`
(default 4), `--effort` (default low).

### Outputs (in `$RUN`)

| File | What it holds |
| --- | --- |
| `seeds.jsonl` | One seed per line: patient, condition or topic, question type, records with citation tags |
| `seeds.map-gaps.json` | Measurements the data records at a condition's visits that the map leaves out |
| `gen-<model>.jsonl` | Raw generations: items, model, prompt hash, tokens, attempt |
| `qa-<model>.jsonl` | Kept pairs in EV-1's row format, plus `response`, `kind`, `condition`, `seed_id`, `dataset`, `generator`, `flags` |
| `qa-<model>.rejected.jsonl` | Rejected pairs with their errors |
| `qa-<model>.redo.txt` | Seeds to generate once more |
| `review-<model>.html` | The review page |

## Using another dataset (e.g. the 1K set)

The pipeline reads two things per dataset, both named by `--dataset`:

- `data/raw/<name>/fhir/`: Synthea FHIR bundles, one `<patient-id>.json` per patient, as
  `synthea/generate.sh` writes them.
- `data/processed/<name>/chunks.jsonl`: the chunker's output for the same files. Seeds only need
  the chunk step, not HAPI or embedding:
  `docker compose exec -T app python -m cli.ingest chunk --fhir-dir data/raw/<name>/fhir --dataset <name>`.
  Evaluating retrieval later also needs the `index` step.

To swap, set `DATASET=<name>` and a new `RUN` folder, and drop `--patients-file`. Later steps read
the dataset name from the seeds file, so only step 1 names it. `--fhir-dir` and `--chunks` override
the folders (Coherent's names differ). `build_seeds.py` stops if the FHIR folder and the chunk file
share no patients.

The gold chunks must match the index being evaluated. If the chunker changes, re-chunk and rerun
`assemble.py`: `gold_chunks` are recomputed with no new LLM calls.

## Seeds

**Patients:** every living patient, except the 5 EV-1 patients. Part 1 uses the 20 in
`part1-patients.txt`: the 15 demo-set patients EV-1 doesn't use, plus 5 that add a child, dialysis,
cancer, pregnancy with diabetes and metabolic syndrome.

**Two seeds per patient.** A *condition seed* is one condition and its linked records. A
*whole-record seed* is a topic about the record as a whole (all current medicines, all active
conditions, ER visits or hospital stays, the most recent visit, weight or blood pressure over time)
with the complete set of records for it. Whole-record seeds replace a patient's second condition
seed until they make up 20% of questions. A patient only gets topics they have records for; a topic
with more than 25 records is skipped, because its answer must cover them all.

**Conditions:** every Condition except social history and admin flags (employment, education,
housing, stress, "Medication review due") and three sensitive findings: intimate partner abuse,
criminal record, drug misuse or abuse. Ranked active first (most linked records first), then
resolved; dental last. A condition whose records mostly repeat a higher one's is dropped (Synthea
codes one event several ways). The first seed is the top-ranked condition; the second is drawn from
the rest by a hash of the patient ID.

**What a condition seed holds:**

| Record | Linked how | Limit |
| --- | --- | --- |
| Condition | the condition itself, every episode | 5 newest |
| Encounter | diagnosis visit + visits whose reason is this condition | 3 newest + diagnosis visit |
| MedicationRequest | names it as reason (+ the Medication record when the drug is named by reference) | 6 drugs |
| Procedure | names it as reason | 5 |
| MedicationAdministration | names it as reason | 2 |
| CarePlan | addresses it | 2 |
| Measurements | from the measurement map, the ones this patient has. Acute: newest 2 readings at the condition's own visits. Chronic: the history chunk (newest 12 readings) | up to 6 kinds, priority 1 first |
| Clinical note | assessment and plan of the diagnosis visit's note | 1, up to 1,200 characters |

**Measurement map** (`measurement-map.csv`): which measurements matter for each condition, keyed by
condition code. Written by an LLM (Claude) from clinical knowledge: 416 conditions (boston-v1's 199
plus 217 new in synthea-boston-1k) and 855 links to 152 measurements; 212 conditions have none
(mostly dental, oral cancers and injuries). Each row has a course (acute or chronic), role (monitor,
diagnose, safety), priority and source. A new dataset's gap report lists any condition the map lacks:
extend the map before generating. Only the
type 2 diabetes rows have a published source (A1c: CMS122; eGFR and urine albumin-creatinine ratio:
CMS951). Fine to reuse in evaluation code; keep it out of MAP's retrieval, or MAP would be graded
against its own answer key.

**Gap report:** each run compares the map with what the data records at each condition's visits.
A measurement counts when it appears at 25% or more of the condition's visits, and at least 3 times
as often as at visits in general. These thresholds only shape the report.

## Questions

Code assigns each seed a question type before the LLM is called, aiming at these shares and
limited to types the seed's records can answer:

| Type | Asks | Share |
| --- | --- | --- |
| `latest_value` | the newest result of a lab or vital | 12% |
| `current_medicines` | medicines prescribed for the condition | 12% |
| `condition_status` | do I have it, is it active, when was it found | 11% |
| `trend` | how a lab or vital for the condition changed | 10% |
| `condition_history` | past episodes, when, what was done | 8% |
| `explanation` | what a result or term in the record means | 8% |
| `visit` | the last visit for the condition and why | 7% |
| `event` | when a procedure or treatment happened | 7% |
| `care_plan` | what the care plan says | 5% |
| `all_medicines` | every medicine taken now (whole record) | 6% |
| `all_conditions` | every active health condition (whole record) | 5% |
| `visit_count` | how many ER visits or hospital stays, and when (whole record) | 4% |
| `last_visit` | the most recent visit of any kind, and why (whole record) | 3% |
| `measurement_trend` | how weight or blood pressure changed (whole record) | 2% |

**Why these weights.** Viewing test results is the most common use of patient portals (90% of
portal users in 2024, then clinical notes at 80%: ASTP/ONC, HINTS 2024). Medicines lead what patients
write in about: 37% of 323 primary-care portal messages in one study, and 47% of patient requests at
two VA medical centers were refills or renewals. The sources support putting results and medicines
first, not the exact percentages, which are our choice. `current_medicines` and `care_plan` run short
of target because few conditions have a linked active prescription or care plan.

- [ASTP/ONC: patient access, HINTS 2024](https://healthit.gov/blog/health-data/how-digitization-of-patient-access-empowered-patients/)
- [Portal message content, incl. North et al.](https://pmc.ncbi.nlm.nih.gov/articles/PMC5546247)
- [VA secure messaging, JAMIA 2017](https://pmc.ncbi.nlm.nih.gov/articles/PMC7651909)

**Wording style.** Each seed also gets one of four styles, drawn by a hash of its ID so the set
mixes them evenly: `short` (a few words, like a search box), `plain` (one complete question),
`casual` (lowercase, loose punctuation, an abbreviation or one small typo) and `context` (says why
they ask, with the reason also drawn by hash from six: a new doctor, travel, a family member asked,
a form for work, school or insurance, going over a recent visit, keeping their own notes; no new
medical facts). Left to choose, the LLM gave "I'm seeing a new doctor next week" to 401 of 487. Without it, questions of
one type read alike ("what was my most recent hemoglobin?" three times in Part 1). The check report
prints the median question length per style.

**Wording rules** (full text in `prompt.md`): first person, or a parent ("my son") for patients under
13; everyday words; never the record's coded names, IDs or the patient's name; never a run of 3 or
more words copied from the records, except the name of their own condition. A condition question stays within that condition, so its whole
answer is in the seed; questions about the whole record come only from whole-record seeds.

## Answers

What MAP should ideally say (full text in `prompt.md`):

- The direct answer first, then details; usually 2 to 5 plain sentences; a short list for 3+ items.
- A citation tag (`[Observation/<id>]`) right after every fact from the record, copied exactly, and
  only tags from the seed. Whole-record answers cover and cite every record in the topic.
- Values and dates exactly as recorded, dates as "June 2, 2026", units as people read them ("mmHg").
  "Latest" is the newest date; if two readings share it, give both. Odd values are reported as
  recorded, with a suggestion to ask the care team.
- Numbers as recorded: no calculated differences, averages, percentages or time spans ("4.4 kg
  lower"), so code can check every number. Counting records is fine ("4 visits").
- One sentence of general background may go uncited. No diagnosis beyond the record, no predictions,
  no advice to change treatment; point to the care team.
- Never say the record lacks something (a seed holds only part of the record). Use notes for what was
  diagnosed, prescribed or planned, never for symptoms, and never bring up social history.

## Checks (`assemble.py`)

| Check | Result |
| --- | --- |
| Answer has no citation | Reject |
| Citation not in the seed, or a miscopied ID that isn't a full ID | Reject |
| Whole-record answer leaves out a record (or a trend skips the newest reading) | Reject |
| Question contains an ID | Reject |
| Date not in a cited record | Reject |
| Value (10 or more, or with a decimal) not in a cited record; counts like "12 medicines" are fine | Flag |
| Question copies 3+ consecutive words from a cited record (its own condition's name is allowed) | Flag |
| Answer has a coded unit ("Cel", "{score}", "mm[Hg]") | Flag |
| Type differs from the one requested | Flag |
| Voice doesn't match the patient's age | Flag |
| Answer talks about records "provided" or "shown" | Flag |

Flagged pairs are kept unless `--strict`. A seed with a rejected or flagged answer gets one more
attempt per prompt version (`generate.py --redo`), and the later attempt wins, so the hardest types
aren't dropped. Pairs a review finds wrong go in `<run>/qa-sonnet.exclude.txt`, one qid per line
(`qid@N` for attempt N only, `# reason` after it), passed with `assemble.py --exclude`.
The report shows target vs. actual share per type, kept, flagged and rejected counts, and the median
share of question words found in the cited records, against a set limit of 50%.

`verify_fhir.py` then reads each patient's whole record. On the 1K run it confirmed all 7,199
citations, and its "latest" check found 4 wrong answers among 10 hits (the other 6 asked about one
past visit). The 4 came from acute conditions, whose seeds show only their own visits' readings;
seeds built from now on record the condition's course, and for acute ones the request tells the LLM
to ask about that visit ("my temperature when I had strep").

What the checks can't catch: a real cited record that is the wrong one, when its date and values
still match; claims with no number ("has gone down"); a correct answer that leaves out what matters;
tone; and whether the question sounds like a real patient. These are left as the limits of an
LLM-generated set.

## Cost

Part 1 (40 seeds, with prompt caching and the second attempts) cost $0.25 with Claude Sonnet 5.5
and $0.013 with Claude Haiku 5.5: about $13 or $0.70 for 2,000 seeds. Sonnet is the default: on
Part 1 it kept 40 of 40 pairs, while Haiku miscopied record IDs in 3 answers (losing one seed) and
left units unreadable ("37.57 Cel").

## Limitations

- Questions and answers aren't reproducible run to run (the seeds are). Each row records the model
  and a hash of the prompt.
- The measurement map is mostly unvalidated LLM judgment.
- Not generated yet: questions the record can't answer, and requests for advice MAP should decline
  (EV-1 has both).
- Synthea quirks reach the answers as recorded: implausible A1c and mixed-unit eGFR in some kidney
  patients, two readings of one test on the same day, note chief complaints unrelated to the visit.
- `split` is by patient, with the names `map_evaluation` uses: `test` is 10% of the patients (100 of
  1,000), the first by sha256 of the patient ID mod 10, then by the full hash (the original rule,
  mod 10 == 0, gave 91, which stay first); `dev` is the rest. Test is for final runs only; nothing tunes on it.
- Whole-record questions can have more gold chunks than K. Report Recall@8 (MAP's agent saw 8 chunks
  per search until PR #45; it now sees 20) with best possible recall, plus @20 and @50; `/rag/search` caps `top_k` at 20 today.

## Getting the data

Two sets, versioned with DVC (tag `dataset_v6`; DVC setup in `data-versioning/README.md`). Each has
`qa.jsonl` (the question file `map_evaluation` reads), `seeds.jsonl` (what the LLM saw) and
`manifest.json` (counts, model, prompt versions, split rule, checksums). The full set also keeps the
raw generations, the rejected pairs and the exclude list.

| Set | Patients | Questions | Use |
| --- | --- | --- | --- |
| `boston-1k`, split `dev` | 900 | 1,749 | Choosing the embedder (Tier 1) |
| `boston-1k`, split `test` | 100 | 194 | Final runs only: Tier 2, and the chosen embedder vs MiniLM in Tier 1. Never tune on it |
| `boston-1k-mini` | 50, all dev | 100 | Building and debugging pipelines |

Patient records: `data/raw/synthea-boston-1k/` (3.3 GB, ~950K chunks) and
`data/raw/synthea-boston-1k-mini/` (53 MB, ~15K chunks). The mini set's patients have small records
and cover every question type; their FHIR files are byte-identical copies from the 1K set.

You need Docker and the team's GCS key: ask Eric for `data-service-account.json` and put it at
`../secrets/data-service-account.json` (next to the repo, never inside it).

```bash
git switch master && git pull
# Only what you need (a plain `dvc pull` downloads everything, ~10.6 GB): the mini set ...
docker compose run --rm -T dvc dvc pull data/raw/synthea-boston-1k-mini data/synth-qa/boston-1k-mini
# ... or the full one
docker compose run --rm -T dvc dvc pull data/raw/synthea-boston-1k data/synth-qa/boston-1k

# Load the patients (Postgres and HAPI up), point the app at them, run Tier 1
docker compose --profile seed run --rm --no-deps ingestion python -m cli.ingest all \
    --fhir-dir data/raw/synthea-boston-1k-mini/fhir --dataset synthea-boston-1k-mini
#   backend/.env.local-docker: RAG_DATASET_ID=synthea-boston-1k-mini, then: docker compose up -d app
uv run python -m map_evaluation.cli data/synth-qa/boston-1k-mini/qa.jsonl --split dev --out results.json
```

Load one set at a time: the 50 mini patients are also in the full set, and chunk IDs are the
search index's primary key, so loading both makes one overwrite the other.
