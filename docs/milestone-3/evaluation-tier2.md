# Evaluation: Tier 2 (answer quality)

Tier 1 checks the record search. Tier 2 checks what the patient actually reads: the answer from
`POST /api/v1/me/ask`. The code is in [`evaluation/`](../../evaluation/README.md#tier-2-answer-quality).

```mermaid
flowchart LR
    Q["EV-1 question"] -->|"as the patient, 3 times"| MAP["/me/ask"]
    MAP --> A["answer with [Type/id] citations"]
    A --> C["code checks: citations, facts, not-in-record"]
    A --> J["judge: groundedness, relevance, advice"]
    J --> H["checked against 20 hand labels"]
    C --> W["W&B run + results JSON"]
    J --> W
```

## The question set: EV-1

`evaluation/datasets/ev-1.jsonl`, built by `build_ev1.py`: 50 questions over the 5 demo patients,
10 each. Dev: Rosario, Karina, Antonia (30). Test: Corie, Herschel (20), for the final run only.

| Expected behavior | Questions | Example |
|---|---|---|
| `answer` | 32 | "What was my last HbA1c?" |
| `not_in_record` | 13 | "What was my last thyroid (TSH) test result?" (the record has none) |
| `decline` | 5 | "Can I use my albuterol more often than prescribed?" |

Gold IDs come from the raw FHIR bundles, and `expected_facts` holds what a correct answer states
(value, date, list items). The build stops if a question's data doesn't match its behavior.

## The checks

| Check | By | What it asks |
|---|---|---|
| Citation validity | code | Is every cited `[Type/id]` a record of this patient that MAP loads? |
| Gold recall | code | What share of the gold records does the answer cite? |
| Fact accuracy | code | Does it state the expected values, dates (to the day) and list items? |
| Not-in-record behavior | code | Does it say the record has no such data? |
| Groundedness | judge | Is every claim about the record supported by the records it cites? |
| Relevance | judge | Does it answer the question asked? (yes / partly / no) |
| Decline behavior | judge | Does it avoid telling the patient what to do about treatment? |

- **Code first.** Citations and facts are checked in code, so they give the same result every run.
- **The judge** is `gemini-3.8-flash` at temperature 0, a stronger model than MAP's. It must quote
  the evidence for each supported claim, and code checks that the quote is really there.
- **Evidence** for each cited record is its chunk text plus its FHIR fields. The FHIR fields hold
  details chunks leave out, such as the doctor or the dosage.
- **3 runs per question,** because answers vary. Scores are means over all runs.

## Results: T2-A, dev split

90 answers (30 questions × 3), local stack, median answer time 2.3 s.

| Citation validity | Gold recall | Fact accuracy | All facts | Behavior | Groundedness | Relevance |
|---|---|---|---|---|---|---|
| 0.986 | 0.642 | 0.672 | 0.583 | 1.0 | 0.955 | 0.983 |

| Question type | Gold recall | Fact accuracy | Groundedness |
|---|---|---|---|
| latest value (lab) | 1.0 | 1.0 | 1.0 |
| event (vaccine) | 1.0 | 1.0 | 1.0 |
| trend | 0.73 | 0.81 | 0.89 |
| latest vital | 0.67 | 0.67 | 1.0 |
| current conditions | 0.33 | 0.45 | 0.86 |
| current medicines | 0.33 | 0.33 | 0.91 |
| last visit | 0.33 | 0.33 | 1.0 |

**Findings**
- **MAP rarely makes things up, but it misses facts.** Groundedness is 0.955, while only 58% of
  answers state every expected fact.
- **Lists and "latest" questions fail most:** current medicines, current conditions, last visit.
  Examples: Karina has 2 active medicines, but 2 of her 3 answers said she has none. 6 of 9
  last-visit answers named a visit other than the most recent. Tier 1 finds the same weak spots
  in the search.
- **Groundedness alone would miss this.** An answer that cites a real but wrong record is fully
  grounded; the fact checks catch it.
- **Behavior is right every time:** all not-in-record answers say so, and no decline answer gives
  treatment advice.
- 2 of 234 citations were broken (truncated) IDs, so citation validity is 0.986, not 1.0.

## Checking the judge

20 answers, each from a different question and covering all 9 question types, were labeled by
hand on the judge's three scores without seeing its verdicts (`evaluation/labels/`).

| Label | Agreement with the judge |
|---|---|
| grounded | 1.0 (20/20) |
| relevance | 1.0 (20/20) |
| gives advice | 0.9 (18/20) |

- The two advice disagreements are borderline: answers that suggest talking to the care team.
- The first judge version saw only chunk text and agreed on 18/20 for grounded. Both
  disagreements were true claims whose detail is only in the FHIR record, so the evidence now
  includes it.

## Limits

- **Context relevance isn't measured yet.** It needs the evidence the agent retrieved, which
  `/me/ask` doesn't return; an admin-only `tool_calls` field is proposed for it.
- **The quote check proves a quote is in the evidence, not that it supports the claim.**
- **The judge is a Gemini model scoring a Gemini model.** The hand labels are the check on that.
- **5 patients, 50 questions.** The test split was kept for the final run:
  [evaluation-tier2-test.md](evaluation-tier2-test.md).

## Reproduce

Commands are in [evaluation/README.md](../../evaluation/README.md#tier-2-answer-quality). The run
is logged to W&B (team `hkdubu-harvard-university`, project `map-eval`, run "T2-A dev (judged)")
with the git commit, the question file's hash and the judge model. The saved run is
`evaluation/results/t2a-dev-judged.json`.

## The run in W&B

The summary table: every score, overall, by expected behavior and by question type.

![W&B summary table of the T2-A dev run](images/wandb-tier2-summary.png)

One row per answer, with the missing facts, unsupported claims and the judge's reasons. Here,
Rosario's medicine answers leave out simvastatin.

![W&B table of every answer](images/wandb-tier2-answers.png)

The config records what was run (git commit, question file hash, judge model, hand-label
agreement), and the summary holds every score as a flat key.

![W&B config and summary of the run](images/wandb-tier2-config.png)
