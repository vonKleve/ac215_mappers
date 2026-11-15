# Evaluation data: synthetic patient questions

To compare embedding models we need many questions whose answers we already know. We generated
1,943 questions that patients might ask about their own records, over 1,000 synthetic Boston
patients. Each comes with an ideal answer that cites a record for every fact, and the IDs of those
records. [Tier 1](evaluation-tier1.md) uses the record IDs to score the record search, and
[Tier 2](evaluation-tier2.md) uses the answers to judge MAP's answers.

Main results:

- 1,943 question-answer pairs from 1,973 seeds (98.5% kept), about 2 per patient, for $15.35 with
  Claude Sonnet 5.5.
- All 7,199 citations point to real records of the right patient, checked against the raw FHIR files.
- Split by patient: 900 dev patients (1,749 questions), 100 test patients (194 questions), and a mini
  set of 50 dev patients (100 questions) for building pipelines.

## Method

```mermaid
flowchart LR
    P["synthea-boston-1k<br>1,000 patients"] --> S["1. Seed<br>code picks the records"]
    S --> G["2. Generate<br>Claude writes a question<br>and a cited answer"]
    G --> C["3. Check<br>reject, flag, verify"]
    C -->|"rejected: one more try"| G
    C --> Q["qa.jsonl<br>question + gold record IDs"]
```

The key idea: code picks the records before the LLM writes anything, and the records an answer
cites become its gold records. So we know where the right answer is for every question, and code
can check every citation.

The patients are [`synthea-boston-1k`](synthetic-patients.md) (`dataset_v4`): 1,000 living patients from Synthea set to
Boston, seed 215. The 123 patients who died during the simulation are skipped.

## Step 1: seeds

A seed is the set of records that one question is about. There are two kinds.

| Seed | Share | What it holds |
|---|---|---|
| Condition | 80% | One condition and the records linked to it: its episodes, the visits for it, the medicines and procedures prescribed for it, its care plan, the assessment and plan from the diagnosis visit's note, and the tests that track it |
| Whole record | 20% | Every record on one topic: current medicines, active conditions, ER visits and hospital stays, the most recent visit, or weight or blood pressure over time. Topics with more than 25 records are skipped |

Each patient gets two seeds: their top-ranked condition (active, with the most linked records) and a
second one picked by a hash of the patient ID. For 1 seed in 5, the second seed is a whole-record
topic instead. Always taking the top two conditions gave mostly prediabetes, obesity and anemia; the
random pick keeps everyday illnesses like sinus infections in the set.

Which tests track which condition comes from a map an LLM wrote (`measurement-map.csv`): 416
conditions linked to 152 tests. For a chronic condition the seed gets the 12 newest readings of each
test; for an acute illness, only the readings from that illness's own visits. The records appear as
the search index's chunk text, so the questions match what the search sees.

Code then gives each seed one question type that its records can answer, aiming at target shares
weighted toward test results and medicines: viewing test results is the most common use of patient
portals (90% of users, ASTP/ONC HINTS 2024), and medicines are the top topic of patients' portal
messages.

![Question types: share of the 1,943 questions](images/synth-qa-question-types.png)

Each seed also gets one of four wording styles, drawn by a hash of its ID, so that questions of one
type don't all read alike:

| Style | Example | Questions |
|---|---|---|
| Short | "latest hemoglobin" | 508 |
| Plain | "What medicine am I taking for my high cholesterol?" | 481 |
| Casual | "whats my latest anxiety score from the gad-7 thing" | 469 |
| Context | "My sister was asking how my drinking scores have changed over the years…" | 485 |

## Step 2: generate

We make one call to Claude Sonnet 5.5 per seed (low effort, JSON output). The request holds the
patient's age and sex, the condition or topic, the question type and style, and the seed's records,
each with a citation tag like `[Observation/<id>]`. Claude writes one question and the ideal answer.
The rules are in [`prompt.md`](../../evaluation/datasets/synth/prompt.md): cite every fact, copy
values and dates exactly, use plain language, give no advice or diagnosis, and calculate nothing, so
that code can check every number.

A real example, the short style for a 26-year-old with anemia:

> **Q:** latest hemoglobin
>
> **A:** Your most recent hemoglobin was 7.27 g/dL on July 21, 2025 [Observation/…063cdb10]. Your
> earlier reading, on July 11, 2022, was 15.15 g/dL [Observation/…8ba04599]. Hemoglobin is the
> protein in red blood cells that carries oxygen. Your care team can explain what this result means
> for you.

The two cited Observations are the question's gold records. Its gold chunks are every chunk that
holds one of them: here the two readings and the patient's hemoglobin history chunk.

We tried two models on 20 patients first. Sonnet kept all 40 answers ($0.25); Haiku kept 39
($0.013) and miscopied record IDs 3 times, so we chose Sonnet.

## Step 3: check

The checks are plain code ([`assemble.py`](../../evaluation/datasets/synth/assemble.py) and
[`verify_fhir.py`](../../evaluation/datasets/synth/verify_fhir.py)).

| Level | What it looks for | What happens |
|---|---|---|
| Reject | No citation; an ID that isn't in the seed or is miscopied; a whole-record answer that leaves out a record; an ID in the question; a date that isn't in a cited record | One more try, then dropped |
| Flag | A value that isn't in a cited record; 3+ words copied from a record (the condition's own name is allowed); coded units like "Cel"; the wrong voice for the patient's age | Kept, listed in the row's `flags` |
| Verify | Against each patient's whole FHIR record, not just the seed: every citation is a real record of the right type, "latest" answers cite the newest reading, "last visit" answers the newest visit | Real errors excluded |
| Report | Question types against their targets; the share of question words found in the cited records | Median 25% (limit 50%) |

| Result | Count |
|---|---|
| Seeds | 1,973 |
| Model calls, with retries and a rerun of the context-style questions | 2,571 |
| Dropped after two failed attempts | 26 |
| Excluded by the whole-record check (stale "latest" answers) | 4 |
| Kept | 1,943 |
| Kept with a flag | 25 |
| Cost | $15.35 |

## Splits

| Set | Patients | Questions | Use |
|---|---|---|---|
| `boston-1k`, dev | 900 | 1,749 | Choosing the embedding model (Tier 1) |
| `boston-1k`, test | 100 | 194 | Final runs only. Never tune on it |
| `boston-1k-mini` | 50, all dev | 100 | Building and debugging pipelines |

The split is by patient, so one patient's questions never sit in both dev and test. The mini
patients have small records and cover every question type.

## Limits

- The gold depends on the LLM citing the right records. Code checks that every citation is a real
  record from the seed and that its dates match, but it can't catch a real record that is the wrong
  one when its values still match, or a claim without a number ("it has gone down").
- The test map is LLM judgment. Only the type 2 diabetes rows come from published quality measures
  (CMS122, CMS951).
- Synthea almost never produces adult asthma, depression or smoking, and has about 3 times Boston's
  rate of heart disease, so the questions follow the same mix.
- Short questions repeat across patients ("my current meds"): 1,396 distinct wordings for 1,943
  questions. The search is per patient, so the same wording still tests different records.
- 173 questions, mostly whole-record ones, have more than 8 gold chunks, so they can't reach full
  Recall@8. Tier 1 reports the best possible recall for them.
- No question asks for something the record doesn't hold or for advice MAP should decline. EV-1 has
  both.
- The questions and answers aren't reproducible from run to run; the seeds are. That is why the set
  is versioned with every raw generation.

## Reproduce

The commands, the full rules and the output format are in
[`evaluation/datasets/synth/REFERENCE.md`](../../evaluation/datasets/synth/REFERENCE.md). The data is in
DVC, tag `dataset_v6`: `data/synth-qa/boston-1k/` and `data/synth-qa/boston-1k-mini/`, with the
patients in `data/raw/synthea-boston-1k/` and `data/raw/synthea-boston-1k-mini/`
([getting the data](../../evaluation/datasets/synth/REFERENCE.md#getting-the-data)).
