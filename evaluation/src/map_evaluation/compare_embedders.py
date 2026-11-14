"""Compare embedding models on Tier 1, with the offline search (map_evaluation.offline).

    uv run python -m map_evaluation.compare_embedders evaluation/datasets/tier1.v2.jsonl --k 5 8 12 20
    uv run python -m map_evaluation.compare_embedders evaluation/datasets/tier1.v2.jsonl \\
        --models BAAI/bge-small-en-v1.5 --k 8 --wandb --wandb-entity <team> --group embedder-sweep

Embeds the dataset's chunks once per model (cached in evaluation/.cache/embeddings/), then runs
every question at every K. No backend or database is needed.
"""
import argparse
import json
import os
import tempfile
from pathlib import Path

from map_evaluation import offline, tracking
from map_evaluation.cli import print_summary
from map_evaluation.runner import evaluate, load_questions, run_config, summarize

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CHUNKS = ROOT / "data" / "processed" / "synthea-boston-v2" / "chunks.jsonl"


def parse_args(argv: list[str] | None) -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("questions", type=Path, help="question file (JSONL)")
    parser.add_argument("--models", nargs="+", default=list(offline.MODELS), choices=list(offline.MODELS),
                        metavar="MODEL", help="default: all of " + ", ".join(offline.MODELS))
    parser.add_argument("--k", type=int, nargs="+", default=[8])
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--chunks", type=Path, default=DEFAULT_CHUNKS, help="the chunker's chunks.jsonl")
    parser.add_argument("--dataset", default="synthea-boston-v2")
    parser.add_argument("--char-budget", type=int, default=offline.BACKEND_CHAR_BUDGET)
    parser.add_argument("--model-cache", type=Path, default=ROOT / "data" / "models",
                        help="where fastembed keeps downloaded models (the backend's MODEL_CACHE_DIR)")
    parser.add_argument("--embedding-cache", type=Path, default=ROOT / "evaluation" / ".cache" / "embeddings")
    parser.add_argument("--out", type=Path, help="folder for one results JSON per model and K")
    wandb = parser.add_argument_group("Weights & Biases (one run per model and K)")
    wandb.add_argument("--wandb", action="store_true")
    wandb.add_argument("--wandb-project", default=os.environ.get("WANDB_PROJECT", "map-eval"))
    wandb.add_argument("--wandb-entity", default=os.environ.get("WANDB_ENTITY"))
    wandb.add_argument("--group", default="embedder-sweep")
    wandb.add_argument("--tags", nargs="*", default=[])
    return parser, parser.parse_args(argv)


def short_name(model: str) -> str:
    return model.rsplit("/", 1)[-1]


def main(argv: list[str] | None = None) -> None:
    parser, args = parse_args(argv)
    questions = load_questions(args.questions, args.split)
    if not questions:
        parser.error(f"no {args.split} questions in {args.questions}")
    chunks = offline.load_chunks(args.chunks, args.dataset, {q.patient_id for q in questions})
    missing = {q.patient_id for q in questions} - {c.patient_id for c in chunks}
    if missing:
        parser.error(f"{len(missing)} question patients have no chunks in {args.chunks} ({args.dataset})")
    wandb = None
    if args.wandb:
        import wandb
    commit = tracking.git_commit()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)

    table: list[tuple[str, int, dict[str, float]]] = []
    for model in args.models:
        spec = offline.MODELS[model]
        print(f"\n=== {model}: embedding {len(chunks)} chunks (cached after the first run)")
        index = offline.build_index(spec, chunks, offline.FastEmbedTexts(model, args.model_cache),
                                    cache_dir=args.embedding_cache, char_budget=args.char_budget)
        for k in args.k:
            results = evaluate(questions, search=index.search, k=k)
            config = run_config(index.search(questions[0].question, questions[0].patient_id, k),
                                k=k, questions=len(questions)) | {
                "search": "offline", "query_prefix": spec.query_prefix, "document_prefix": spec.document_prefix,
                "chunks_file_sha256": tracking.file_sha256(args.chunks)}
            summary = summarize(results)
            print_summary(config, summary)
            table.append((model, k, summary["all"]))

            payload = json.dumps({"config": config, "summary": summary,
                                  "results": [r.model_dump() for r in results]}, indent=2)
            name = f"tier1-{args.split}-{short_name(model)}-k{k}"
            path = args.out / f"{name}.json" if args.out else None
            if path:
                path.write_text(payload, encoding="utf-8")
            if wandb is not None:
                with tempfile.TemporaryDirectory() as tmp:
                    results_path = path or Path(tmp) / f"{name}.json"
                    if not path:
                        results_path.write_text(payload, encoding="utf-8")
                    url = tracking.log_run(
                        wandb, project=args.wandb_project, entity=args.wandb_entity, name=name,
                        group=args.group, tags=[*args.tags, "offline-search"],
                        config=tracking.wandb_config(config, questions_path=args.questions, split=args.split,
                                                     commit=commit),
                        summary=summary, results=results, questions_path=args.questions,
                        results_path=results_path)
                print("W&B run:", url)

    print(f"\n{'model':38}{'K':>4}{'recall':>9}{'MRR':>8}{'MAP':>8}{'hit':>8}{'deliv.recall':>14}")
    for model, k, row in table:
        print(f"{model:38}{k:>4}{row['found.recall']:9.3f}{row['found.mrr']:8.3f}"
              f"{row['found.average_precision']:8.3f}{row['found.hit']:8.3f}{row['delivered.recall']:14.3f}")


if __name__ == "__main__":
    main()
