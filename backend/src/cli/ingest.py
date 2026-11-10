"""Ingestion command line. Run from the repo root, e.g. inside the app container:

    docker compose exec app python -m cli.ingest <command> [options]

Commands
  download-coherent   download the Coherent subset into data/raw/coherent/
  load-hapi           load FHIR bundles into HAPI (keeps Synthea IDs, skips patients already loaded)
  chunk               turn FHIR bundles into chunks: data/processed/<dataset>/chunks.jsonl
  index               embed the chunks into pgvector (ehr_db.chunks); skips chunks already stored
  all                 load-hapi, then chunk, then index
  stats               what's in the vector store
  search              retrieve one patient's top chunks for a question (to check retrieval)

The default dataset is synthea-boston-v2 (FHIR bundles in data/raw/synthea-boston-v2/fhir).
For Coherent, pass --dataset coherent-11-07-2022 --fhir-dir data/raw/coherent/fhir.
load-hapi, chunk and all take --patients ID [ID ...] to use only some patients; the demo seed job
(compose.yaml) loads 5 of synthea-boston-v2's patients this way, as dataset synthea-boston-v2-demo.
"""
import argparse
import sys
from pathlib import Path

from application import ingest, telemetry
from application.settings import get_settings

DEFAULT_DATASET = "synthea-boston-v2"
LOAD_FAILED = "Some bundles failed to load into HAPI (listed above)."


SERVICE_NAME = "map-ingestion"
# The commands that change HAPI or the index; each start is logged with its configuration
DATA_COMMANDS = ("load-hapi", "chunk", "index", "all")


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")   # odd characters in notes on some consoles
    settings = get_settings()
    default_fhir_dir = settings.data_dir / "raw" / DEFAULT_DATASET / "fhir"

    ap = argparse.ArgumentParser(prog="python -m cli.ingest",
                                 description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)

    def patients_arg(p):
        p.add_argument("--patients", nargs="+", metavar="ID",
                       help="only these patients (the patient ID in each bundle's file name); "
                            "shared bundles are always loaded")

    def data_args(p, fhir=True, index=False):
        if fhir:
            p.add_argument("--fhir-dir", type=Path, default=default_fhir_dir,
                           help=f"folder of FHIR bundles (default: {default_fhir_dir.as_posix()})")
            patients_arg(p)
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
    patients_arg(p)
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
        from cli import coherent_download
        coherent_download.main(argv[1:])
        return 0
    args = ap.parse_args(argv)
    telemetry.configure_logging(SERVICE_NAME)
    if args.command in DATA_COMMANDS:
        telemetry.log_service_started(SERVICE_NAME, {"command": args.command,
                                                     "dataset": getattr(args, "dataset", None)})

    try:
        if args.command == "load-hapi":
            if ingest.load_hapi(settings, args.fhir_dir, limit=args.limit, force=args.force,
                                patients=args.patients):
                print(LOAD_FAILED)
                return 1
            return 0

        if args.command == "chunk":
            ingest.chunk(settings, args.fhir_dir, args.dataset, limit=args.limit,
                         patients=args.patients)
            return 0

        if args.command == "index":
            ingest.index(settings, args.dataset, reset=args.reset, limit=args.limit)
            return 0

        if args.command == "all":
            failed = ingest.ingest_dataset(settings, args.fhir_dir, args.dataset, limit=args.limit,
                                           reset=args.reset, patients=args.patients,
                                           on_load_failed=lambda _: print(LOAD_FAILED))
            return 1 if failed else 0
    except (ingest.ChunksNotFoundError, ingest.UnknownPatientsError) as err:
        print(err)
        return 1

    if args.command == "stats":
        stats = ingest.index_stats(settings)
        if not stats:
            print("The vector store is empty.")
        for dataset, by_type, info in stats:
            extra = f", {info.embedding_model}, indexed {info.indexed_at[:16]}" if info else ""
            print(f"{dataset}: {sum(by_type.values())} chunks{extra}")
            for rtype, n in by_type.items():
                print(f"  {rtype:28s}{n}")
        return 0

    return _search(settings, args, ap)     # args.command == "search"


def _search(settings, args, ap) -> int:
    patients = ingest.list_patients(settings)
    if args.list_patients:
        for pid, desc in patients:
            print(f"{pid}  {desc}")
        return 0
    if not (args.patient and args.question):
        ap.error("search needs --patient and a question (or --list-patients)")
    matches = ingest.match_patients(patients, args.patient)
    if len(matches) != 1:
        print(f"'{args.patient}' matched {len(matches)} patients; be more specific "
              f"(or use --list-patients).")
        for pid, d in matches[:10]:
            print(f"  {pid}  {d}")
        return 1
    pid, desc = matches[0]
    hits = ingest.search_patient(settings, pid, args.question, k=args.k,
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
