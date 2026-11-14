# Evaluation: Tier 1 (record search)

Tier 1 measures how well the record search finds the records that answer a patient's question. It
scores only the search results, before the LLM writes an answer, so it is cheap to run and gives the
same numbers every time. We use it to compare search settings and embedding models.
[Tier 2](evaluation-tier2.md) evaluates the answers.

Main results:

- With MiniLM, our current embedding model, 82% of the records that answer a question appear in the
  top 8 search results (Recall@8 = 0.82).
- On 200 patients from the synthetic question set, `BAAI/bge-base-en-v1.5` raises Recall@8 by 0.11
  over MiniLM, so we chose it as our next embedding model. We haven't used the test split yet.

## Method

```mermaid
flowchart LR
    Q["question<br>+ gold record IDs"] --> S{"search"}
    S -->|"over HTTP"| B["backend<br>/api/v1/rag/search"]
    S -->|"offline, any embedding model"| O["map_evaluation.offline"]
    B --> R["top K chunks"]
    O --> R
    R --> M["metrics at K"]
    M --> W["W&B run<br>+ results JSON"]
```

For each question we know which FHIR records contain the answer. We call them gold records, and the
chunks that contain them gold chunks. Gold records come from the raw patient data, not from the
search index, so the search can't influence them.

The search runs in one of two ways. The CLI sends each question to the backend's search endpoint
over HTTP. For models the backend doesn't support yet, an offline copy of the search runs in memory.
It searches only the patient's own chunks, ranks them by cosine distance, keeps the top K, and
applies the backend's 20,000-character limit. With MiniLM, both return exactly the same chunks.

We report results at K = 8, because the agent asks for 8 chunks per search. Patients are split into
dev and test: we compare models on dev and keep test for a single final run.

| Metric | Meaning |
|---|---|
| Recall@K | Share of the gold records found in the top K chunks |
| Hit@K | Whether at least one gold chunk is in the top K |
| MRR@K | 1 / rank of the first gold chunk |
| MAP@K | Mean average precision: how close to the top the gold chunks are |
| Precision@K | Share of the top K chunks that are gold chunks |
| Best possible Recall@K | The highest Recall@K any search could reach, for questions with more gold chunks than K |

The code is in [`evaluation/`](../../evaluation/README.md). The [evaluation pipeline](evaluation-pipeline.md)
runs Tier 1 against the deployed `app` and fails if Recall@8 drops below 0.7.

## Baseline: MiniLM

We ran the dev split of `tier1.v2.jsonl` (188 questions about 14 patients, generated from templates)
against the backend over HTTP.

| K | 5 | 8 | 12 | 20 |
|---|---|---|---|---|
| Recall@K | 0.69 | 0.82 | 0.87 | 0.91 |

| Question type | Questions | Key metrics at K = 8 | Best possible Recall@8 |
|---|---|---|---|
| Event | 66 | Hit 0.98, MRR 0.48 | 1.00 |
| Trend | 42 | Recall 0.88, MAP 0.94 | 1.00 |
| Latest value | 44 | Hit 0.77, MRR 0.53 | 1.00 |
| Current conditions | 20 | Recall 0.55, MAP 0.26 | 0.95 |
| Current medicines | 16 | Recall 0.49, MAP 0.24 | 1.00 |

Event and trend questions score high. For latest-value questions, the search usually finds the right
record but ranks it low. Questions about current medicines and current conditions score lowest,
even though the right records are in the index, so the problem is ranking, not missing data. A medicine that was
prescribed many times produces many chunks that differ only in date and status, and they compete
for the top 8 places. The character limit never removed a chunk, and no search returned another
patient's records.

## Choosing an embedding model

We compared five embedding models on dev patients, to pick one candidate to test against MiniLM. All five run
on CPU with fastembed, as in the backend, and each uses the query and document prefixes it was
trained with.

We used the [synthetic question set](../../evaluation/datasets/synth/README.md) over
`synthea-boston-1k`. It has 50 "mini" patients for testing the code, 900 dev patients and 100 test
patients. Embedding all dev patients would take many hours per model on a CPU, so we sampled 200
dev patients at random, which gives 389 questions.

Results at K = 8:

| Model | Dimensions | Recall | MRR | MAP | Hit |
|---|---|---|---|---|---|
| `sentence-transformers/all-MiniLM-L6-v2` (current) | 384 | 0.599 | 0.611 | 0.443 | 0.771 |
| **`BAAI/bge-base-en-v1.5`** | 768 | **0.707** | 0.696 | 0.497 | **0.866** |
| `nomic-ai/nomic-embed-text-v1.5` | 768 | 0.677 | **0.725** | **0.501** | 0.859 |
| `BAAI/bge-small-en-v1.5` | 384 | 0.671 | 0.688 | 0.489 | 0.830 |
| `snowflake/snowflake-arctic-embed-s` | 384 | 0.586 | 0.621 | 0.416 | 0.776 |

![Change from MiniLM at K=8](images/tier1-gain-vs-minilm.png)

The intervals in the chart are 95% confidence intervals from a paired bootstrap that resamples
patients, so all questions of a patient stay together. bge-base is significantly better than
bge-small (Recall +0.037 [0.003, 0.069], Hit +0.036 [0.002, 0.071]). The difference between
bge-base and nomic is not significant on any metric.

![Recall@K for each model](images/tier1-recall-by-k.png)

The choice doesn't depend on K. bge-base has the highest recall at every K we tried, about 0.10
above MiniLM.

![Recall@8 by question type](images/tier1-recall-by-type.png)

The largest gains are on current medicines (0.18 to 0.51) and last visit (0.33 to 0.58), which were
also among the weakest question types in Tier 2. bge-base is slightly worse on condition history,
care plan and visit questions. Questions that ask for all medicines or all conditions score low with
every model, because they have more gold chunks than K.

We chose `BAAI/bge-base-en-v1.5`. It has the best Recall@8 and Hit@8, it is the only model
significantly better than bge-small, and it performs as well as nomic while embedding several times
faster.

To switch, the backend needs the embedding model as a setting (MiniLM is hard-coded today), a
768-dimension vector column, the bge-base query prefix, and a re-index. After that, we will compare
bge-base and MiniLM once on the test split, in both Tier 1 and Tier 2.

## Limitations

- The model comparison used the offline search. It gives the same results as the backend for
  MiniLM, but the backend can't serve the other models yet. The final test run will go through the
  backend.
- We used 200 of the 900 dev patients, sampled at random with a fixed seed.
- The synthetic questions were written by an LLM. A script checks every cited record against the raw
  data, but the LLM can still cite a real but wrong record, for example an older measurement as "the
  latest".
- Tier 1 sends the question text to the search as is. In the app, the agent writes its own search
  query, so Tier 1 measures the search, not the agent's queries.
- We didn't measure model size or query latency. We still need to check that bge-base is fast enough
  in the cloud `app`.

## W&B runs

The runs are in the W&B project `map-eval` (team `hkdubu-harvard-university`). Each run logs its
settings, the git commit, and hashes of its input files.

| Group | Runs | Contents |
|---|---|---|
| `k-sweep-v2` | `tier1-dev-k<K>` | The MiniLM baseline over HTTP, `tier1.v2.jsonl` dev |
| `embedder-sweep`, tag `dev200` | `tier1-dev-<model>-k<K>`, 20 runs | The model comparison: 5 models at K = 5, 8, 12 and 20. Filter by `k = 8` to compare the models |

## Rules for comparisons

- Develop on the mini set, choose models on dev, and run the test split only once. Never choose a
  model or a K based on test results.
- Compare models on the same questions and the same chunks. Don't change the chunker during a
  comparison, because the gold chunks depend on it.
- Load one dataset per database. Chunks are keyed by ID only, so two overlapping datasets overwrite
  each other, and the missing patients silently count as misses.
- Before reading any result, check which dataset the backend serves (`RAG_DATASET_ID`).

The commands are in [evaluation/README.md](../../evaluation/README.md).
