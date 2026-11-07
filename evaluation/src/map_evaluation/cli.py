"""Run Tier 1 against a running backend.

    uv run python -m map_evaluation.cli evaluation/smoke/smoke-demo.v0.jsonl --out results.json
"""
import argparse
import json
import os
from pathlib import Path

from map_evaluation.client import SearchClient
from map_evaluation.runner import evaluate, load_questions, run_config, summarize

COLUMNS = ("n", "found.recall", "delivered.recall", "found.precision", "found.mrr",
           "found.average_precision", "found.hit", "found.best_possible_recall")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("questions", type=Path, help="question file (JSONL)")
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--k", type=int, default=8, help="results per search; the agent uses 8")
    # Test patients are run once, at the end, so they have to be asked for
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--out", type=Path, help="write the config, summary and per-question results as JSON")
    args = parser.parse_args(argv)

    questions = load_questions(args.questions, args.split)
    if not questions:
        parser.error(f"no {args.split} questions in {args.questions}")

    client = SearchClient(args.base_url, id_token=os.environ.get("EVAL_ID_TOKEN"))
    client.login(questions[0].patient_id)
    # The first search loads the embedding model, which would distort the timings
    warm_up = client.search(questions[0].question, questions[0].patient_id, args.k)
    results = evaluate(questions, search=client.search, k=args.k)
    config = run_config(warm_up, k=args.k, questions=len(questions))
    summary = summarize(results)

    print(json.dumps(config))
    print(f"{'':20}" + "".join(f"{column.removeprefix('found.')[:17]:>18}" for column in COLUMNS))
    for name, row in summary.items():
        print(f"{name:20}" + "".join(f"{row[column]:18.2f}" for column in COLUMNS))
    print({key: round(summary["all"][key], 3) for key in
           ("search_seconds.p50", "search_seconds.p95", "out_of_scope_chunks")})

    if args.out:
        args.out.write_text(json.dumps({"config": config, "summary": summary,
                                        "results": [r.model_dump() for r in results]}, indent=2),
                            encoding="utf-8")


if __name__ == "__main__":
    main()
