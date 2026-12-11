"""The ingestion fixture and in-memory stand-ins for HAPI, the vector store and the embedding
model, shared by the test_ingestion_*.py files.

The fixture (tests/fixtures/ingestion/fhir) is a folder shaped like Synthea's output:

  Rosa (ROSA, file <id>.json, as synthea/generate.sh names it): three HbA1c readings (a history
    chunk), one blood pressure panel (a single reading: no history), a visit note of over 2,000
    characters stored twice as Synthea does (a DiagnosticReport and a DocumentReference), a PNG in
    a report and a JPEG Media (described, never embedded), one record of most of the other types
    the chunker writes a sentence for, and a Claim, an ExplanationOfBenefit and a Provenance
    (never loaded, never chunked).
  Tom (TOM, file First_Last_<id>.json, Synthea's own naming): deceased, two eGFR readings, a
    Device (the chunker's generic sentence), a DocumentReference that links a DICOM file, a Claim.
  hospitalInformation... and practitionerInformation...: the clinic, its location and Dr. Moss,
    whom the patient bundles reference by identifier (an NPI), not by ID.
"""
import copy
import json
from collections.abc import Collection, Iterator, Sequence
from pathlib import Path

import numpy as np

from domains.retrieval.chunks import Chunk, RetrievedChunk
from domains.retrieval.embeddings.base import Embedder
from domains.retrieval.store.base import ChunkStore, DatasetInfo
from ingestion.ports import FhirClient, FhirError

FIXTURE_DIR = Path(__file__).parents[1] / "fixtures" / "ingestion" / "fhir"
ROSA = "a0000000-0000-4000-8000-000000000001"
TOM = "b0000000-0000-4000-8000-000000000001"
ROSA_FILE = FIXTURE_DIR / f"{ROSA}.json"
TOM_FILE = FIXTURE_DIR / f"Tom789_Becker12_{TOM}.json"
SHARED_FILES = ["hospitalInformation1733000000000.json", "practitionerInformation1733000000000.json"]
CLINIC = "c0000000-0000-4000-8000-000000000001"            # Organization
CLINIC_LOCATION = "c0000000-0000-4000-8000-000000000002"   # Location
DOCTOR = "c0000000-0000-4000-8000-000000000010"            # Practitioner
DOCTOR_NPI = "9999994711"


def rosa(n: int) -> str:
    """The ID of Rosa's record number n, e.g. rosa(22) for her latest HbA1c."""
    return f"a0000000-0000-4000-8000-{n:012d}"


def tom(n: int) -> str:
    return f"b0000000-0000-4000-8000-{n:012d}"


# Rosa's visit note, and the same note again in a DocumentReference
NOTE_REPORT, NOTE_DOCUMENT = rosa(31), rosa(32)


def fixture_resources(*paths: Path) -> list[dict]:
    """The resources of these bundles (default: every bundle in the fixture), as written."""
    resources = []
    for path in paths or sorted(FIXTURE_DIR.glob("*.json")):
        bundle = json.loads(path.read_text(encoding="utf-8"))
        resources += [e["resource"] for e in bundle["entry"]]
    return resources


def resource(resource_id: str) -> dict:
    [found] = [r for r in fixture_resources() if r["id"] == resource_id]
    return found


def references(node: object) -> Iterator[str]:
    """Every "reference" value inside a resource (or a list of them)."""
    if isinstance(node, dict):
        if isinstance(node.get("reference"), str):
            yield node["reference"]
        for value in node.values():
            yield from references(value)
    elif isinstance(node, list):
        for value in node:
            yield from references(value)


class FakeHapi(FhirClient):
    """HAPI in memory. A transaction is applied as the server applies it, or refused whole:

    - an entry is stored under the Type/<id> of its PUT;
    - a urn:uuid reference becomes the Type/<id> of the entry with that fullUrl;
    - a reference by identifier (Type?identifier=system|value) is searched among the stored
      records, and exactly one must match (HAPI answers 412 otherwise);
    - every Type/<id> reference must point at a record stored or in the same transaction.

    refuse_patients: patient IDs whose bundle the server refuses (HTTP 422).
    """

    def __init__(self, refuse_patients: Collection[str] = ()) -> None:
        self.records: dict[tuple[str, str], dict] = {}
        self.transactions: list[dict] = []
        self.ready_checks = 0
        self.refuse_patients = set(refuse_patients)

    def wait_until_ready(self, timeout_s: float = 300) -> None:
        self.ready_checks += 1

    def transaction(self, bundle: dict) -> dict:
        self.transactions.append(bundle)
        targets: dict[str, str] = {}
        for e in bundle["entry"]:
            request = e["request"]
            if request["method"] != "PUT":
                raise FhirError(f"HTTP 400: expected PUT <Type>/<id>, got {request['method']} {request['url']}")
            if e.get("fullUrl"):
                targets[e["fullUrl"]] = request["url"]
        staged: dict[tuple[str, str], dict] = {}
        for e in bundle["entry"]:
            r = copy.deepcopy(e["resource"])
            if r["resourceType"] == "Patient" and r["id"] in self.refuse_patients:
                raise FhirError(f"HTTP 422: Patient/{r['id']} refused")
            self._resolve(r, targets)
            rtype, rid = e["request"]["url"].split("/")
            staged[(rtype, rid)] = r
        known = self.records.keys() | staged.keys()
        for ref in references(list(staged.values())):
            if tuple(ref.split("/")) not in known:
                raise FhirError(f"HTTP 400: {ref} is not on the server")
        self.records.update(staged)
        return {"resourceType": "Bundle", "type": "transaction-response"}

    def _resolve(self, node: object, targets: dict[str, str]) -> None:
        if isinstance(node, dict):
            ref = node.get("reference")
            if isinstance(ref, str) and ref.startswith("urn:uuid:"):
                if ref not in targets:
                    raise FhirError(f"HTTP 400: no entry in the transaction has fullUrl {ref}")
                node["reference"] = targets[ref]
            elif isinstance(ref, str) and "?identifier=" in ref:
                node["reference"] = self._search(ref)
            for value in node.values():
                self._resolve(value, targets)
        elif isinstance(node, list):
            for value in node:
                self._resolve(value, targets)

    def _search(self, query: str) -> str:
        rtype, identifier = query.split("?identifier=", 1)
        system, _, value = identifier.partition("|")
        matches = [f"{t}/{i}" for (t, i), r in self.records.items() if t == rtype and any(
            ident.get("system") == system and ident.get("value") == value for ident in r.get("identifier", []))]
        if len(matches) != 1:
            raise FhirError(f"HTTP 412: {len(matches)} records match {query}")
        return matches[0]

    def exists(self, resource_type: str, resource_id: str) -> bool:
        return (resource_type, resource_id) in self.records

    def read(self, resource_type: str, resource_id: str) -> dict | None:
        return self.records.get((resource_type, resource_id))

    def count(self, resource_type: str) -> int:
        return sum(1 for rtype, _ in self.records if rtype == resource_type)


class FakeEmbedder(Embedder):
    """Three numbers per text, made from the text, and a record of every batch it was given."""

    def __init__(self, model_name: str = "fake-embedder") -> None:
        self._model_name = model_name
        self.batches: list[list[str]] = []

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dim(self) -> int:
        return 3

    @staticmethod
    def vector(text: str) -> np.ndarray:
        return np.array([len(text), text.count(" "), 1.0], dtype=np.float32)

    def embed_documents(self, texts: Sequence[str]) -> list[np.ndarray]:
        self.batches.append(list(texts))
        return [self.vector(t) for t in texts]

    def embed_query(self, text: str) -> np.ndarray:
        return self.vector(text)

    @property
    def embedded(self) -> list[str]:
        """Every text embedded so far, in order."""
        return [t for batch in self.batches for t in batch]


class InMemoryChunkStore(ChunkStore):
    """The vector store in memory, one row per (dataset, chunk ID). search returns the patient's
    chunks in the order they were written, at distance 0."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], tuple[Chunk, np.ndarray]] = {}
        self.datasets: dict[str, DatasetInfo] = {}
        self.schema_dims: list[int] = []

    def chunks(self, dataset: str) -> list[Chunk]:
        return [c for (d, _), (c, _) in self.rows.items() if d == dataset]

    def ensure_schema(self, dim: int) -> None:
        self.schema_dims.append(dim)

    def upsert(self, chunks: Sequence[Chunk], embeddings: Sequence[np.ndarray]) -> None:
        for c, e in zip(chunks, embeddings, strict=True):
            self.rows[(c.dataset, c.id)] = (c, e)

    def existing_ids(self, dataset: str) -> set[str]:
        return {i for d, i in self.rows if d == dataset}

    def delete_dataset(self, dataset: str) -> int:
        doomed = [key for key in self.rows if key[0] == dataset]
        for key in doomed:
            del self.rows[key]
        self.datasets.pop(dataset, None)
        return len(doomed)

    def record_dataset(self, dataset: str, embedding_model: str) -> DatasetInfo:
        info = DatasetInfo(dataset, embedding_model, len(self.existing_ids(dataset)), "2026-12-11T00:00:00+00:00")
        self.datasets[dataset] = info
        return info

    def dataset_info(self, dataset: str) -> DatasetInfo | None:
        return self.datasets.get(dataset)

    def search(self, patient_id: str, query_embedding: np.ndarray, k: int = 5,
               resource_types: Sequence[str] | None = None,
               dataset: str | None = None) -> list[RetrievedChunk]:
        found = [c for (d, _), (c, _) in self.rows.items()
                 if c.patient_id == patient_id and dataset in (None, d)
                 and (not resource_types or c.resource_type in resource_types)]
        return [RetrievedChunk(**c.model_dump(), distance=0.0) for c in found[:k]]

    def get(self, ids: Sequence[str]) -> list[Chunk]:
        by_id = {c.id: c for c, _ in self.rows.values()}
        return [by_id[i] for i in ids if i in by_id]

    def list_patients(self, dataset: str | None = None) -> list[tuple[str, str]]:
        return sorted((c.patient_id, c.text) for (d, _), (c, _) in self.rows.items()
                      if c.resource_type == "Patient" and dataset in (None, d))

    def stats(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for (dataset, _), (c, _) in self.rows.items():
            out.setdefault(dataset, {}).setdefault(c.resource_type, 0)
            out[dataset][c.resource_type] += 1
        return out
