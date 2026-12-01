"""Run Tier 1 against a running backend.

    uv run python -m map_evaluation.cli evaluation/smoke/smoke-demo.v0.jsonl --out results.json
    uv run python -m map_evaluation.cli questions.jsonl --k 5 8 12 --wandb --group k-sweep
"""
import argparse
import json
import os
import tempfile
from pathlib import Path

from map_evaluation import tracking
from map_evaluation.client import SearchClient, admin_password_from_env
from map_evaluation.runner import evaluate, load_questions, run_config, summarize

COLUMNS = ("n", "found.recall", "delivered.recall", "found.precision", "found.mrr",
           "found.average_precision", "found.hit", "found.best_possible_recall")


def parse_args(argv: list[str] | None) -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("questions", type=Path, help="question file (JSONL)")
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--k", type=int, nargs="+", default=[8],
                        help="results per search; the agent uses 8. Several values run once each")
    # Test patients are run once, at the end, so they have to be asked for
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--out", type=Path, help="write the config, summary and per-question results as JSON"
                                                 " (with several K, one file each: results-k8.json)")
    wandb = parser.add_argument_group("Weights & Biases (one run per K)")
    wandb.add_argument("--wandb", action="store_true", help="log each run to W&B; needs `wandb login` first")
    wandb.add_argument("--wandb-project", default=os.environ.get("WANDB_PROJECT", "map-eval"))
    wandb.add_argument("--wandb-entity", default=os.environ.get("WANDB_ENTITY"), help="the W&B team")
    wandb.add_argument("--group", help="groups the runs of one experiment, e.g. k-sweep")
    wandb.add_argument("--run-name", help="default: tier1-<split>-k<K>")
    wandb.add_argument("--tags", nargs="*", default=[])
    wandb.add_argument("--config", action="append", default=[], metavar="KEY=VALUE",
                       help="add to the run's config, e.g. pipeline_job=<id>; repeat for more")
    return parser, parser.parse_args(argv)


def extra_config(pairs: list[str], parser: argparse.ArgumentParser) -> dict[str, str]:
    if bad := [pair for pair in pairs if "=" not in pair]:
        parser.error(f"--config takes KEY=VALUE, not {bad[0]}")
    return dict(pair.split("=", 1) for pair in pairs)


def out_path(out: Path, k: int, several: bool) -> Path:
    return out.with_name(f"{out.stem}-k{k}{out.suffix}") if several else out


def print_summary(config: dict[str, object], summary: dict[str, dict[str, float]]) -> None:
    print(json.dumps(config))
    print(f"{'':20}" + "".join(f"{column.removeprefix('found.')[:17]:>18}" for column in COLUMNS))
    for name, row in summary.items():
        print(f"{name:20}" + "".join(f"{row[column]:18.2f}" for column in COLUMNS))
    print({key: round(summary["all"][key], 3) for key in
           ("search_seconds.p50", "search_seconds.p95", "out_of_scope_chunks")})


def main(argv: list[str] | None = None) -> None:
    parser, args = parse_args(argv)
    questions = load_questions(args.questions, args.split)
    if not questions:
        parser.error(f"no {args.split} questions in {args.questions}")
    if args.run_name and len(args.k) > 1:
        parser.error("--run-name names one run; with several K, leave it out")
    extra = extra_config(args.config, parser)
    wandb = None
    if args.wandb:
        import wandb   # only when asked: plain runs and the tests work without a W&B login

    client = SearchClient(args.base_url, admin_password=admin_password_from_env(),
                          id_token=os.environ.get("EVAL_ID_TOKEN"))
    client.login(questions[0].patient_id)
    # The first search loads the embedding model, which would distort the timings
    client.search(questions[0].question, questions[0].patient_id, max(args.k))
    commit = tracking.git_commit()

    for k in args.k:
        results = evaluate(questions, search=client.search, k=k)
        # Read after the run, so the config describes the backend the results came from
        config = run_config(client.search(questions[0].question, questions[0].patient_id, k),
                            k=k, questions=len(questions))
        summary = summarize(results)
        print_summary(config, summary)

        payload = json.dumps({"config": config, "summary": summary,
                              "results": [r.model_dump() for r in results]}, indent=2)
        if args.out:
            path = out_path(args.out, k, len(args.k) > 1)
            path.write_text(payload, encoding="utf-8")
        if wandb is not None:
            with tempfile.TemporaryDirectory() as tmp:
                results_path = path if args.out else Path(tmp) / f"results-k{k}.json"
                if not args.out:
                    results_path.write_text(payload, encoding="utf-8")
                url = tracking.log_run(
                    wandb, project=args.wandb_project, entity=args.wandb_entity,
                    name=args.run_name or f"tier1-{args.split}-k{k}", group=args.group, tags=args.tags,
                    config=tracking.wandb_config(config, questions_path=args.questions, split=args.split,
                                                 commit=commit) | extra,
                    summary=summary, results=results, questions_path=args.questions, results_path=results_path)
            print("W&B run:", url)


if __name__ == "__main__":
    main()
