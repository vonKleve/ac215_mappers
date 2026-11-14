# Evaluation: Tier 1 (retrieval)

Tier 1 checks the record search, the step before the answer. It asks whether a patient's question
brings back the records that answer it. It needs no LLM, so it is cheap and gives the same result
every run. That makes it the place to compare search settings and embedding models before
[Tier 2](evaluation-tier2.md) scores the answers. The code is in
[`evaluation/`](../../evaluation/README.md).

```mermaid
flowchart LR
    Q["question + gold record IDs"] --> S{"search"}
    S -->|"over HTTP"| B["/rag/search on the backend"]
    S -->|"offline, any embedding model"| O["map_evaluation.offline"]
    B --> R["top K chunks"]
    O --> R
    R --> M["Recall, Precision, MRR, MAP, Hit @K"]
    M --> W["W&B run + results JSON"]
```

## What is measured

Each question carries its gold: the FHIR IDs that answer it (`gold_ids`), taken from the raw
records and never from the search index, and every chunk that holds one of them (`gold_chunks`).

| Metric | Question it answers |
|---|---|
| Recall@K | What share of the gold IDs are in the top K? One history chunk can cover a whole trend. |
| Hit@K | Is at least one gold chunk in the top K? |
| MRR@K | How high is the first gold chunk? (1 / its rank) |
| MAP@K | Are the gold chunks near the top? Divided by min(gold chunks, K). |
| Precision@K | What share of the top K are gold chunks? |
| Best possible Recall@K | The highest Recall@K any search could reach, when a question has more gold chunks than K. |

- **Found vs delivered.** The search returns K chunks ("found"). The backend's ContextBuilder then
  keeps them in rank order while they fit in 20,000 characters ("delivered"). Delivered is what the
  agent sees.
- **K=8 is the main number,** because the agent asks for 8 chunks per search. K = 5, 12 and 20 show
  whether a different K would help.
- **Split by patient.** Dev patients are for tuning and choosing. Test patients are used once, for
  the final run.

## The tools

| Piece | What it does |
|---|---|
| `POST /api/v1/rag/search` (#16) | The backend's search, with its settings, for admin sessions only. |
| `map_evaluation.cli` (#20) | Runs a question file against the backend over HTTP, at one or more K. |
| `--wandb` (#21) | Logs one W&B run per K: config, every metric, a per-question table, the question file and the results. |
| `tier1.v2.jsonl` (#22) | 266 template questions over the 20 `synthea-boston-v2` patients. |
| `map_evaluation.compare_embedders` (#38) | Runs Tier 1 for several embedding models with the offline search, with no backend. |
| Vertex AI pipeline (#40) | Runs Tier 1 against the deployed `app` in the cloud, and fails when Recall@8 drops under 0.7: [evaluation-pipeline.md](evaluation-pipeline.md). |

The offline search repeats the backend's search in memory, from the same `chunks.jsonl`:
- it searches only the asking patient's chunks;
- it ranks them by exact cosine distance and keeps the top K;
- it applies the 20,000-character budget.

With MiniLM it returns the same chunks, in the same order, as `/rag/search` for all 188 v2 dev
questions at K = 5, 8, 12 and 20.

## Results

### 1. Baseline: MiniLM on the Tier 1 question set

`tier1.v2.jsonl`, dev split: 14 patients and 188 questions, run over HTTP against the backend.
The setup is MiniLM with the 20,000-character budget. The runs are in W&B group `k-sweep-v2`.

| K | 5 | 8 | 12 | 20 |
|---|---|---|---|---|
| Recall@K | 0.69 | 0.82 | 0.87 | 0.91 |

Each question type is scored on the metrics that fit it, at K=8:

| Question type | Questions | Main metrics at K=8 | Best possible Recall@8 |
|---|---|---|---|
| Latest value | 44 | Hit 0.77, MRR 0.53 | 1.00 |
| Event | 66 | Hit 0.98, MRR 0.48 | 1.00 |
| Trend | 42 | Recall 0.88, MAP 0.94 | 1.00 |
| Current medicines | 16 | Recall 0.49, MAP 0.24 | 1.00 |
| Current conditions | 20 | Recall 0.55, MAP 0.26 | 0.95 |

- Event and trend questions are nearly solved at K=8.
- Latest-value questions usually find the right record but rank it low.
- Current medicines and conditions are the weakest, although a search could reach 1.00 and 0.95.
  The right records are in the index, so the gap comes from ranking. A medicine prescribed many
  times gives many chunks that differ only in date and status.
- The character budget never dropped a chunk (found = delivered), and no run returned another
  patient's records.

### 2. Embedding model comparison

The course asks for model experiments tracked in W&B and compared on held-out data. We compared
embedding models: Tier 1 picks the best candidate on dev, then the candidate and MiniLM go through
Tier 1 and Tier 2 on the test split.

**Data.** We used Eric's synthetic Q&A set over `synthea-boston-1k`
([README](../../evaluation/datasets/synth/README.md)). Its splits:

| Split | Patients | Questions | Use |
|---|---|---|---|
| mini | 50 | 100 | building and testing the code only |
| dev | 900 | 1,749 | choosing the model |
| test | 100 | 194 | the final run only |

Embedding all of dev (about 600K chunks) on CPU takes many hours per model, so we sampled
**200 dev patients at random (seed 215), leaving out the 50 mini patients.** That gives 389
questions and 139,391 chunks, and all 1,534 gold chunks are in the sample.

**Models.** All run on CPU through fastembed, as the backend does, each with the query and
document prefixes it was trained with.

| Model | Dimensions | Note |
|---|---|---|
| `sentence-transformers/all-MiniLM-L6-v2` | 384 | the backend today, no prefixes |
| `BAAI/bge-small-en-v1.5` | 384 | |
| `snowflake/snowflake-arctic-embed-s` | 384 | |
| `BAAI/bge-base-en-v1.5` | 768 | |
| `nomic-ai/nomic-embed-text-v1.5` | 768 | 8,192-token context, the slowest to embed |

**Results at K=8.** 200 dev patients, 389 questions:

| Model | Recall | MRR | MAP | Hit |
|---|---|---|---|---|
| MiniLM (today) | 0.599 | 0.611 | 0.443 | 0.771 |
| **bge-base-en-v1.5** | **0.707** | 0.696 | 0.497 | **0.866** |
| nomic-embed-text-v1.5 | 0.677 | **0.725** | **0.501** | 0.859 |
| bge-small-en-v1.5 | 0.671 | 0.688 | 0.489 | 0.830 |
| snowflake-arctic-embed-s | 0.586 | 0.621 | 0.416 | 0.776 |

**Change from MiniLM at K=8.** The table gives the mean change with its 95% interval. The interval
comes from a paired bootstrap that resamples patients, 4,000 times, so questions of one patient
stay together.

| Model | Recall | MRR | Hit |
|---|---|---|---|
| bge-base | +0.108 [0.073, 0.145] | +0.085 [0.049, 0.123] | +0.095 [0.056, 0.138] |
| nomic | +0.078 [0.044, 0.112] | +0.114 [0.081, 0.148] | +0.087 [0.048, 0.128] |
| bge-small | +0.072 [0.033, 0.111] | +0.078 [0.040, 0.118] | +0.059 [0.018, 0.104] |
| arctic | −0.013 [−0.052, 0.024] | +0.011 [−0.028, 0.050] | +0.005 [−0.038, 0.049] |

![Change from MiniLM at K=8](images/tier1-gain-vs-minilm.png)

Between the top three, at K=8:
- **bge-base vs bge-small:** Recall +0.037 [0.003, 0.069] and Hit +0.036 [0.002, 0.071]. Both are clear of zero.
- **bge-base vs nomic:** no metric is clear of zero. bge-base has the higher Recall, and nomic the higher MRR.

![Recall@K for each model](images/tier1-recall-by-k.png)

**K does not change the choice.** bge-base has the highest Recall at every K. Its lead over
MiniLM stays at about +0.10, and MRR barely moves with K. bge-base, nomic and bge-small beat
MiniLM at every K. The one exception is nomic's Hit@20.

![Recall@8 by question type](images/tier1-recall-by-type.png)

**By question type** (Recall@8, MiniLM to bge-base):

| Question type | Questions | MiniLM | bge-base |
|---|---|---|---|
| Current medicines | 41 | 0.18 | 0.51 |
| Visit count | 10 | 0.47 | 0.90 |
| Measurement trend | 9 | 0.48 | 0.89 |
| Last visit | 12 | 0.33 | 0.58 |
| Latest value | 54 | 0.74 | 0.84 |
| Trend | 46 | 0.81 | 0.91 |
| Condition history | 31 | 0.73 | 0.71 |
| Care plan | 21 | 0.86 | 0.85 |
| Visit | 20 | 0.73 | 0.72 |

bge-base gains most on the types Tier 2 found weakest: current medicines and last visit. It loses
a little on condition history, care plan and visit questions. All-medicines and all-conditions
questions stay low for every model (Recall@8 ≤ 0.47 and ≤ 0.55): they have more gold chunks than K.

**Choice: `BAAI/bge-base-en-v1.5`.**
- It has the highest Recall@8 and Hit@8.
- It is the only candidate clearly above bge-small.
- It ties nomic, which is several times slower to embed and ran out of memory on long notes until
  batches were sized by text length.

**What the switch takes:**
- the embedding model as a backend setting (MiniLM is hard-coded today);
- a 768-dimension vector column;
- the query prefix `Represent this sentence for searching relevant passages: `;
- a re-index.

The test split has not been used. The final run compares bge-base with MiniLM on it once, in
Tier 1 and Tier 2.

An earlier pass on the mini set favoured bge-small. The mini set is for testing code, and its 100
questions are too few to separate the models. The choice above is made on dev.

## Limits

- **Offline, not through MAP.** The comparison uses the offline search. It matches the backend
  for MiniLM, but the other models are not served by the backend yet. The final test run goes
  through the backend once bge-base is switched in.
- **A sample of dev.** 200 of the 900 dev patients, chosen at random and fixed by the seed.
- **The questions are generated by an LLM.** Code checks every citation against the raw FHIR
  record. An LLM can still cite the wrong real record, for example an older reading as "the
  latest" (see the synthetic set's README).
- **The search text is the question as written.** In the app, the agent writes its own search
  text, so Tier 1 measures the search, not the agent's query.
- **Model size and query time are not logged.** The cloud `app` runs on 1 CPU and 1 GiB.
  bge-base (about 110M parameters) has to fit there, which is to be checked when it is deployed.
- **The bootstrap is a short script outside the package.** The per-question results it reads are
  in the W&B runs.

## W&B

Team `hkdubu-harvard-university`, project `map-eval`:

| Group | Runs | What |
|---|---|---|
| `k-sweep-v2` | `tier1-dev-k<K>` | Baseline over HTTP, `tier1.v2.jsonl` dev |
| `embedder-sweep`, tag `dev200` | `tier1-dev-<model>-k<K>`, 20 runs | The comparison: 5 models × K = 5, 8, 12, 20 |

Each run's config holds:
- the embedding model and K;
- the query and document prefixes;
- the character budget;
- the git commit;
- the SHA-256 of the question file and of the chunk file.

Filter the group by `k = 8` to compare the models side by side.

---

# Handbook

Every command runs from the repo root.

- **uv:** use version 0.13.1 or later. With an older uv, write `uvx uv@0.13.1 run` in place of `uv run`.
- **W&B:** run `wandb login` once with your own API key, then add
  `--wandb --wandb-entity hkdubu-harvard-university` to any command below.

## A. Smoke test (5 questions, the demo stack)

```bash
docker compose --profile seed up -d          # first time: loads the 5 demo patients
docker compose up -d app
uv run python -m map_evaluation.cli evaluation/smoke/smoke-demo.v0.jsonl
```

Expected: mean Recall@8 0.57, and 0 out-of-scope chunks. These 5 questions only show that the
pipeline works.

## B. The Tier 1 question set over HTTP (all 20 v2 patients)

1. Load all 20 patients:

   ```bash
   docker compose --profile seed run --rm --no-deps ingestion python -m cli.ingest all \
       --fhir-dir data/raw/synthea-boston-v2/fhir --dataset synthea-boston-v2
   ```

2. In `backend/.env.local-docker`, set `RAG_DATASET_ID=synthea-boston-v2`. Do not commit this change.
3. Recreate the backend, and check that it prints `synthea-boston-v2`:

   ```bash
   docker compose up -d --force-recreate app
   docker compose exec app printenv RAG_DATASET_ID
   ```

4. Run the dev split at every K:

   ```bash
   uv run python -m map_evaluation.cli evaluation/datasets/tier1.v2.jsonl --k 5 8 12 20
   ```

5. To go back to the demo, set `RAG_DATASET_ID=synthea-boston-v2-demo` again, then:

   ```bash
   docker compose --profile seed up -d
   docker compose up -d --force-recreate app
   ```

Expected: 188 questions, Recall 0.69, 0.82, 0.87 and 0.91 at K = 5, 8, 12 and 20.

**If every metric is 0,** check the first line of the output. If it shows
`synthea-boston-v2-demo`, the backend still serves the demo: repeat steps 2 and 3.

## C. Compare embedding models (offline, the 200-patient dev sample)

No backend, database or HAPI is needed; Docker is used only for DVC and the chunker. You need the
team's DVC key at `../secrets/data-service-account.json`.

1. Pull the question set (a few MB):

   ```bash
   docker compose run --rm -T dvc dvc pull data/synth-qa/boston-1k data/synth-qa/boston-1k-mini
   ```

2. Draw the sample. It is the same 200 patients every time:

   ```bash
   mkdir -p evaluation/.cache/dev200
   python - <<'EOF'
   import json, random
   q = [json.loads(l) for l in open("data/synth-qa/boston-1k/qa.jsonl", encoding="utf-8")]
   mini = {json.loads(l)["patient_id"] for l in open("data/synth-qa/boston-1k-mini/qa.jsonl", encoding="utf-8")}
   pool = sorted({r["patient_id"] for r in q if r["split"] == "dev"} - mini)
   random.Random(215).shuffle(pool)
   pick = set(pool[:200])
   rows = [r for r in q if r["patient_id"] in pick]
   with open("evaluation/.cache/dev200/qa.jsonl", "w", encoding="utf-8", newline="\n") as f:
       f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
   with open("evaluation/.cache/dev200/patients.txt", "w") as f:
       f.write("\n".join(sorted(pick)) + "\n")
   print(len(pick), "patients,", len(rows), "questions")   # 200 patients, 389 questions
   EOF
   ```

3. Pull only those 200 records and the 2 shared files, about 0.5 GB instead of 3.3 GB:

   ```bash
   T=$(sed 's#^#data/raw/synthea-boston-1k/fhir/#; s#$#.json#' evaluation/.cache/dev200/patients.txt | tr '\n' ' ')
   docker compose run --rm -T dvc dvc pull \
       data/raw/synthea-boston-1k/fhir/hospitalInformation.json \
       data/raw/synthea-boston-1k/fhir/practitionerInformation.json $T
   ```

4. Chunk them. This writes `data/processed/synthea-boston-1k-dev200/chunks.jsonl`, with 139,391 chunks:

   ```bash
   docker compose --profile seed run --rm --no-deps ingestion python -m cli.ingest chunk \
       --fhir-dir data/raw/synthea-boston-1k/fhir --dataset synthea-boston-1k-dev200
   ```

5. Run the 5 models at every K. Add the W&B flags to log the runs:

   ```bash
   uv run python -m map_evaluation.compare_embedders evaluation/.cache/dev200/qa.jsonl \
       --chunks data/processed/synthea-boston-1k-dev200/chunks.jsonl \
       --dataset synthea-boston-1k-dev200 --k 5 8 12 20 --out evaluation/.cache/dev200/results \
       --group embedder-sweep --tags dev200
   ```

   `--models` picks some of the models. The embeddings are cached in `evaluation/.cache/embeddings/`,
   so a second run only searches and scores.

How long it takes, on a laptop CPU:

| Models | Embedding time |
|---|---|
| MiniLM, bge-small, arctic | about 20–40 minutes each |
| bge-base, nomic | one to a few hours each |

Keep the machine awake, and on power.

## D. The final run on the test split (once)

Run it after the backend can serve bge-base. Run Tier 1 once per model, on the backend that serves
it, with the same question file:

```bash
uv run python -m map_evaluation.cli data/synth-qa/boston-1k/qa.jsonl --split test --k 8 \
    --wandb --wandb-entity hkdubu-harvard-university --group final-test
```

- The test split is 100 patients and 194 questions. The backend must serve those patients: load and
  index them under the dataset the backend reads.
- Tier 2 runs on the same backends; see [evaluation-tier2.md](evaluation-tier2.md).

## Rules

- **Mini to build, dev to choose, test once.** Never pick a model or a K on test.
- **Compare models on the same questions and chunks.** A score on one set can't be compared with a
  score on another.
- **Don't change the chunker during a comparison.** The gold chunks come from today's chunker.
- **One dataset per database.** Chunks are keyed by ID alone, so loading two overlapping datasets
  makes one overwrite the other. The missing patients then score as misses, with no error.
- **Check the dataset the backend serves** (`RAG_DATASET_ID`) before reading any number.
