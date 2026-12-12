"""Which dataset each copy of app serves (env/datasets.yaml): the cluster's app the live one, the
Cloud Run copy, which the evaluation pipeline scores, the candidate. Each ingestion job loads the
dataset its app serves.

The stack setting datasetsFile names another file (the tests use it); without it, env/datasets.yaml.
"""
from dataclasses import dataclass
from pathlib import Path

import yaml

from config import config

DATASETS_FILE = Path(__file__).parent.parent / "env" / "datasets.yaml"


@dataclass(frozen=True)
class Dataset:
    name: str                    # RAG_DATASET_ID: the index's name in the database
    folder: str                  # data/raw/<folder>/fhir, in DVC and in the bundles bucket
    patients: tuple[str, ...]    # only these patients; empty: the whole folder

    def ingest_args(self) -> list[str]:
        """The ingestion job's arguments: load this dataset (python -m cli.ingest all ...)."""
        args = ["-m", "cli.ingest", "all", "--fhir-dir", f"data/raw/{self.folder}/fhir", "--dataset", self.name]
        return args + (["--patients", *self.patients] if self.patients else [])


def load(path: Path) -> tuple[Dataset, Dataset]:
    """(live, candidate) from a datasets file. A name that isn't listed under `datasets` stops the
    program here, before anything is deployed."""
    spec = yaml.safe_load(path.read_text(encoding="utf-8"))
    listed = spec.get("datasets") or {}

    def dataset(role: str) -> Dataset:
        name = spec.get(role)
        if name not in listed:
            raise ValueError(f"{path.name}: {role} is {name!r}, which is not under `datasets` "
                             f"({', '.join(listed) or 'none listed'})")
        entry = listed[name]
        return Dataset(name, entry["folder"], tuple(entry.get("patients") or ()))

    return dataset("live"), dataset("candidate")


live, candidate = load(Path(config.get("datasetsFile") or DATASETS_FILE))
