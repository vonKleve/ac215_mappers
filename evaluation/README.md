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
│   └── metrics.py    # Recall@K, Precision@K, MRR@K, MAP@K, Hit@K, best possible Recall@K
└── tests/
```

## Metrics

Recall@K counts gold IDs, so one history chunk can cover a whole trend. The other metrics
count chunks: a chunk is a hit when it holds at least one gold ID. MAP@K divides by
min(chunks that hold a gold ID, K).

## Run the tests

```bash
uv run pytest evaluation/tests
```
