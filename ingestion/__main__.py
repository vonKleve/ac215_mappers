"""Ingestion command line. Run from the repo root, e.g. inside the app container:

    docker compose exec rag-app python -m ingestion <command> [options]

Commands
  download-coherent   download the Coherent subset into data/raw/coherent/
  load-hapi           load FHIR bundles into HAPI (keeps Synthea IDs, skips patients already loaded)
  chunk               turn FHIR bundles into chunks: data/processed/<dataset>/chunks.jsonl
  index               embed the chunks into pgvector (ehr_db.chunks); skips chunks already stored
  all                 load-hapi, then chunk, then index
  stats               what's in the vector store
  search              retrieve one patient's top chunks for a question (to check retrieval)
"""
import argparse
import sys
from pathlib import Path

from shared.settings import get_settings

DEFAULT_DATASET = "coherent-11-07-2022"


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")   # odd characters in notes on some consoles
    settings = get_settings()
    default_fhir_dir = settings.data_dir / "raw" / "coherent" / "fhir"

    ap = argparse.ArgumentParser(prog="python -m ingestion",
                                 description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)

    def data_args(p, fhir=True, index=False):
        if fhir:
            p.add_argument("--fhir-dir", type=Path, default=default_fhir_dir,
                           help=f"folder of FHIR bundles (default: {default_fhir_dir.as_posix()})")
        p.add_argument("--dataset", default=DEFAULT_DATASET,
                       help=f"dataset name/version tag (default: {DEFAULT_DATASET})")
        p.add_argument("--limit", type=int, help="only the first N patients (for quick tests)")
        if index:
            p.add_argument("--reset", action="store_true",
                           help="delete this dataset's chunks from the vector store and re-embed all")

    sub.add_parser("download-coherent", add_help=False,
                   help="download the Coherent subset (--list / --dry-run supported)")
    p = sub.add_parser("load-hapi", help="load FHIR bundles into HAPI")
    p.add_argument("--fhir-dir", type=Path, default=default_fhir_dir)
    p.add_argument("--limit", type=int, help="only the first N patients")
    p.add_argument("--force", action="store_true", help="reload patients that are already in HAPI")
    data_args(sub.add_parser("chunk", help="build chunks.jsonl from FHIR bundles"))
    data_args(sub.add_parser("index", help="embed chunks into pgvector"), fhir=False, index=True)
    p = sub.add_parser("all", help="load-hapi, chunk, index")
    data_args(p, index=True)
    sub.add_parser("stats", help="what's in the vector store")
    p = sub.add_parser("search", help="top chunks for one patient")
    p.add_argument("question", nargs="?")
    p.add_argument("--patient", help="part of the patient's name (digits optional) or start of the UUID")
    p.add_argument("--k", type=int, default=5)
    p.add_argument("--types", nargs="+", help="only these resource types, e.g. ObservationSeries")
    p.add_argument("--dataset", help=f"only this dataset, e.g. {DEFAULT_DATASET} (default: all datasets)")
    p.add_argument("--list-patients", action="store_true")

    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "download-coherent":      # pass its own flags straight through
        from ingestion import coherent_download
        coherent_download.main(argv[1:])
        return 0
    args = ap.parse_args(argv)

    failed: set[str] = set()
    if args.command in ("load-hapi", "all"):
        from ingestion.fhir_loader import load_directory
        from shared.fhir.hapi_client import HapiFhirClient
        report = load_directory(HapiFhirClient(settings.hapi_url), args.fhir_dir,
                                limit=args.limit, force=getattr(args, "force", False))
        failed = set(report.failed)
        if failed:
            print("Some bundles failed to load into HAPI (listed above).")
            if args.command == "load-hapi":
                return 1

    if args.command in ("chunk", "all"):
        from ingestion.chunker import build_chunks
        # In 'all', patients that failed to load are left out, so every chunk can be
        # looked up in HAPI. Run 'chunk' on its own to chunk everything regardless.
        build_chunks(args.fhir_dir, _processed_dir(settings, args.dataset), args.dataset,
                     limit=args.limit, exclude=failed)

    if args.command in ("index", "all"):
        from ingestion.indexer import index_chunks
        chunks_path = _processed_dir(settings, args.dataset) / "chunks.jsonl"
        if not chunks_path.exists():
            print(f"{chunks_path} not found: run the 'chunk' command first.")
            return 1
        index_chunks(chunks_path, args.dataset, _store(settings), _embedder(settings),
                     reset=args.reset, limit=args.limit if args.command == "index" else None)

    if args.command == "stats":
        from domains.retrieval.store.pgvector_store import PgVectorStore
        store = PgVectorStore(settings.database_url)
        stats = store.stats()
        if not stats:
            print("The vector store is empty.")
        for dataset, by_type in stats.items():
            info = store.dataset_info(dataset)
            extra = f", {info.embedding_model}, indexed {info.indexed_at[:16]}" if info else ""
            print(f"{dataset}: {sum(by_type.values())} chunks{extra}")
            for rtype, n in by_type.items():
                print(f"  {rtype:28s}{n}")

    if args.command == "search":
        return _search(settings, args, ap)
    return 1 if failed else 0


def _processed_dir(settings, dataset: str) -> Path:
    return settings.data_dir / "processed" / dataset


def _store(settings):
    from domains.retrieval.store.pgvector_store import PgVectorStore
    return PgVectorStore(settings.database_url)


def _embedder(settings):
    from domains.retrieval.embeddings.fastembed_embedder import FastEmbedEmbedder
    print(f"loading embedding model {settings.embedding_model} ...")
    return FastEmbedEmbedder(settings.embedding_model, settings.model_cache_dir)


def _search(settings, args, ap) -> int:
    import re
    store = _store(settings)
    patients = store.list_patients()
    if args.list_patients:
        for pid, desc in patients:
            print(f"{pid}  {desc}")
        return 0
    if not (args.patient and args.question):
        ap.error("search needs --patient and a question (or --list-patients)")
    needle = args.patient.lower()
    name = re.sub(r"\d+", "", needle).strip()
    matches = [(pid, d) for pid, d in patients
               if pid.startswith(needle) or (name and name in d.lower())]
    if len(matches) != 1:
        print(f"'{args.patient}' matched {len(matches)} patients; be more specific "
              f"(or use --list-patients).")
        for pid, d in matches[:10]:
            print(f"  {pid}  {d}")
        return 1
    pid, desc = matches[0]
    embedder = _embedder(settings)
    hits = store.search(pid, embedder.embed_query(args.question), k=args.k,
                        resource_types=args.types, dataset=args.dataset)
    print(f"\n{desc}\nPatient ID: {pid}\nQuestion: {args.question}\n")
    for rank, h in enumerate(hits, 1):
        print(f"--- #{rank}  [{h.resource_type}/{h.id}]  date {h.date or 'n/a'}  "
              f"distance {h.distance:.3f}")
        print(h.text if len(h.text) <= 1200 else h.text[:1200] + "\n  ...(truncated)")
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
