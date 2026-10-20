"""Loading only some patients (--patients): the loader and the chunker pick the same bundles."""
import json
from pathlib import Path

import pytest

from ingestion.chunker import build_chunks
from ingestion.fhir_loader import (UnknownPatientsError, load_directory, ordered_files,
                                   to_upsert_transaction)
from ingestion.ports import FhirClient

ANN = "aaaaaaaa-1111-2222-3333-444444444444"
BEN = "bbbbbbbb-1111-2222-3333-444444444444"
CY = "cccccccc-1111-2222-3333-444444444444"
UNKNOWN = "dddddddd-1111-2222-3333-444444444444"


def patient_bundle(patient_id: str, given: str) -> dict:
    """A minimal Synthea-style bundle: every entry a POST, plus a billing record."""
    return {"resourceType": "Bundle", "type": "transaction", "entry": [
        {"fullUrl": f"urn:uuid:{patient_id}", "request": {"method": "POST", "url": "Patient"},
         "resource": {"resourceType": "Patient", "id": patient_id, "gender": "female",
                      "birthDate": "1990-01-01", "name": [{"given": [f"{given}12"], "family": "Doe34"}]}},
        {"fullUrl": f"urn:uuid:obs-{patient_id[:8]}", "request": {"method": "POST", "url": "Observation"},
         "resource": {"resourceType": "Observation", "id": f"obs-{patient_id[:8]}",
                      "effectiveDateTime": "2020-05-01T10:00:00Z",
                      "category": [{"coding": [{"display": "laboratory"}]}],
                      "code": {"coding": [{"code": "4548-4", "display": "Hemoglobin A1c"}]},
                      "valueQuantity": {"value": 5.6, "unit": "%"}}},
        {"fullUrl": f"urn:uuid:claim-{patient_id[:8]}", "request": {"method": "POST", "url": "Claim"},
         "resource": {"resourceType": "Claim", "id": f"claim-{patient_id[:8]}"}},
    ]}


@pytest.fixture
def fhir_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "fhir"
    folder.mkdir()
    shared = {"resourceType": "Bundle", "type": "batch", "entry": [
        {"request": {"method": "POST", "url": "Organization"},
         "resource": {"resourceType": "Organization", "id": "org-1", "name": "Clinic"}}]}
    (folder / "hospitalInformation.json").write_text(json.dumps(shared), encoding="utf-8")
    (folder / f"{ANN}.json").write_text(json.dumps(patient_bundle(ANN, "Ann")), encoding="utf-8")
    # Synthea's own naming (First_Last_<id>.json), as in the Coherent data set
    (folder / f"Ben56_Doe34_{BEN}.json").write_text(json.dumps(patient_bundle(BEN, "Ben")), encoding="utf-8")
    (folder / f"{CY}.json").write_text(json.dumps(patient_bundle(CY, "Cy")), encoding="utf-8")
    return folder


class RecordingFhirClient(FhirClient):
    def __init__(self) -> None:
        self.ready_checks = 0
        self.transactions: list[dict] = []

    def wait_until_ready(self, timeout_s: float = 300) -> None:
        self.ready_checks += 1

    def transaction(self, bundle: dict) -> dict:
        self.transactions.append(bundle)
        return {}

    def exists(self, resource_type: str, resource_id: str) -> bool:
        return False

    def read(self, resource_type: str, resource_id: str) -> dict | None:
        return None

    def count(self, resource_type: str) -> int:
        return len(self.transactions)


def patient_ids(transactions: list[dict]) -> set[str]:
    return {e["resource"]["id"] for tx in transactions for e in tx["entry"]
            if e["resource"]["resourceType"] == "Patient"}


def test_without_a_selection_every_patient_bundle_is_used(fhir_dir: Path) -> None:
    shared, bundles = ordered_files(fhir_dir)

    assert [f.name for f in shared] == ["hospitalInformation.json"]
    assert len(bundles) == 3


def test_a_selection_keeps_those_patients_and_every_shared_bundle(fhir_dir: Path) -> None:
    shared, bundles = ordered_files(fhir_dir, [CY, BEN])

    assert [f.name for f in shared] == ["hospitalInformation.json"]
    assert sorted(f.name for f in bundles) == sorted([f"Ben56_Doe34_{BEN}.json", f"{CY}.json"])


def test_an_unknown_patient_fails_before_anything_is_loaded(fhir_dir: Path) -> None:
    client = RecordingFhirClient()

    with pytest.raises(UnknownPatientsError, match=UNKNOWN):
        load_directory(client, fhir_dir, patients=[ANN, UNKNOWN])

    assert client.ready_checks == 0
    assert client.transactions == []


def test_the_loader_and_the_chunker_use_the_same_patients(fhir_dir: Path, tmp_path: Path) -> None:
    client = RecordingFhirClient()
    report = load_directory(client, fhir_dir, patients=[ANN, BEN])
    chunks_path = build_chunks(fhir_dir, tmp_path / "processed", "demo", patients=[ANN, BEN])

    chunks = [json.loads(line) for line in chunks_path.read_text(encoding="utf-8").splitlines()]
    manifest = json.loads((tmp_path / "processed" / "manifest.json").read_text(encoding="utf-8"))
    assert len(report.loaded) == 3          # the shared bundle + 2 patients
    assert patient_ids(client.transactions) == {ANN, BEN}
    assert {c["patient_id"] for c in chunks} == {ANN, BEN}
    assert {c["dataset"] for c in chunks} == {"demo"}
    assert manifest["patients"] == 2


def test_loading_keeps_synthea_ids_and_leaves_out_billing() -> None:
    tx = to_upsert_transaction(patient_bundle(ANN, "Ann"))

    assert [e["request"] for e in tx["entry"]] == [
        {"method": "PUT", "url": f"Patient/{ANN}"},
        {"method": "PUT", "url": f"Observation/obs-{ANN[:8]}"},
    ]
