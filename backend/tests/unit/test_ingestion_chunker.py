"""The chunker on the ingestion fixture: one sentence per record, cited by its FHIR ID; notes
decoded and split; lab histories; attachments described, never embedded."""
import base64
import json
import re
from pathlib import Path

import pytest

from ingestion.chunker import MAX_NOTE_CHARS, build_chunks, process_bundle, split_note
from ingestion.fhir_loader import SKIP_TYPES
from ingestion_fixture import (FIXTURE_DIR, NOTE_DOCUMENT, NOTE_REPORT, ROSA, ROSA_FILE, TOM, TOM_FILE,
                               fixture_resources, resource, rosa, tom)


@pytest.fixture(scope="module")
def chunks() -> dict[str, dict]:
    """Rosa's and Tom's chunks, by chunk ID."""
    return {c["id"]: c for path in (ROSA_FILE, TOM_FILE) for c in process_bundle(path)}


def paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]


def test_each_record_is_one_sentence_cited_by_its_fhir_id(chunks: dict[str, dict]) -> None:
    for r in fixture_resources(ROSA_FILE, TOM_FILE):
        if r["resourceType"] in SKIP_TYPES or r["id"] in (NOTE_REPORT, NOTE_DOCUMENT):
            continue
        c = chunks[r["id"]]
        assert (c["resource_type"], c["source_ids"]) == (r["resourceType"], [r["id"]])
        assert c["patient_id"] == (ROSA if r["id"].startswith("a") else TOM)
        assert "\n" not in c["text"]


def test_billing_and_audit_records_give_no_chunk(chunks: dict[str, dict]) -> None:
    skipped = [r["id"] for r in fixture_resources(ROSA_FILE, TOM_FILE) if r["resourceType"] in SKIP_TYPES]

    assert len(skipped) == 4
    assert not [i for i in skipped if i in chunks or any(i in c["source_ids"] for c in chunks.values())]


@pytest.mark.parametrize(("record_id", "sentence"), [
    (ROSA, "Patient: Rosa Delgado, gender female, born 1961-04-12"),
    (TOM, "Patient: Tom Becker, gender male, born 1948-09-30, died 2025-01-15"),
    (rosa(3), ("Encounter on 2024-03-05: General examination of patient (procedure) (AMB), "
               "reason: Essential hypertension (disorder)")),
    (rosa(11), "Condition: Acute viral pharyngitis (disorder), status Resolved, onset 2024-02-10, resolved 2024-02-24"),
    (rosa(22), "Laboratory on 2024-03-05: Hemoglobin A1c/Hemoglobin.total in Blood = 6.8 %"),
    (rosa(23), ("Vital Signs on 2024-03-05: Blood pressure panel with all children optional. "
                "Systolic Blood Pressure: 138 mm[Hg]; Diastolic Blood Pressure: 88 mm[Hg]")),
    (rosa(24), "Survey on 2024-03-05: Tobacco smoking status = Never smoked tobacco (finding)"),
    (rosa(40), ("Medication prescribed on 2022-03-01: lisinopril 10 MG Oral Tablet, status active, "
                "reason: Essential hypertension (disorder)")),
    (rosa(41), "Immunization on 2023-10-01: Influenza, seasonal, injectable, preservative free"),
    (rosa(44), "Allergy: Peanut (substance), recorded 2001-05-02, criticality high, reactions: Hives"),
    (rosa(35), "Imaging study on 2024-03-05: Plain chest X-ray (procedure) (DX of Thoracic structure (body structure))"),
    (tom(50), "Device: Implantable cardiac pacemaker (physical object)"),
])
def test_the_sentence_says_what_the_record_says(chunks: dict[str, dict], record_id: str, sentence: str) -> None:
    assert chunks[record_id]["text"] == sentence


def test_names_lose_synthea_digits(chunks: dict[str, dict]) -> None:
    text = "\n".join(c["text"] for c in chunks.values())

    assert resource(ROSA)["name"][0]["given"] == ["Rosa123"]
    assert not re.search(r"(Rosa|Delgado|Tom|Becker)\d", text)


def test_a_long_note_is_decoded_and_split_at_2000_characters(chunks: dict[str, dict]) -> None:
    note = base64.b64decode(resource(NOTE_REPORT)["presentedForm"][0]["data"]).decode("utf-8")
    pieces = [chunks[f"{NOTE_REPORT}#0"], chunks[f"{NOTE_REPORT}#1"]]
    header = "Clinical note (History and physical note) dated 2024-03-05:\n"

    assert len(note.strip()) > MAX_NOTE_CHARS
    assert f"{NOTE_REPORT}#2" not in chunks
    assert all(p["text"].startswith(header) for p in pieces)
    bodies = [p["text"].removeprefix(header) for p in pieces]
    assert all(len(body) <= MAX_NOTE_CHARS for body in bodies)
    assert paragraphs("\n\n".join(bodies)) == paragraphs(note)       # nothing lost, nothing added
    assert all((p["source_ids"], p["date"]) == ([NOTE_REPORT], "2024-03-05") for p in pieces)


def test_the_same_note_stored_twice_is_chunked_once(chunks: dict[str, dict]) -> None:
    # Synthea writes each note into a DiagnosticReport and again into a DocumentReference
    notes = [c for c in chunks.values() if c["text"].startswith("Clinical note")]

    assert resource(NOTE_DOCUMENT)["content"][0]["attachment"]["data"] == \
        resource(NOTE_REPORT)["presentedForm"][0]["data"]
    assert {tuple(c["source_ids"]) for c in notes} == {(NOTE_REPORT,)}
    assert not [i for i in chunks if i.startswith(NOTE_DOCUMENT)]


def test_a_paragraph_longer_than_the_limit_is_cut() -> None:
    assert [len(piece) for piece in split_note("x" * 4500)] == [2000, 2000, 500]


def test_a_lab_with_three_readings_gets_one_history_chunk_citing_all_three(chunks: dict[str, dict]) -> None:
    [history] = [c for c in chunks.values() if c["resource_type"] == "ObservationSeries" and c["patient_id"] == ROSA]

    assert history["id"] == f"series:{ROSA}:hemoglobin-a1c-hemoglobin-total-in-blood"
    assert history["source_ids"] == [rosa(20), rosa(21), rosa(22)]      # oldest first
    assert history["date"] == "2024-03-05"                               # the latest reading
    assert history["text"].splitlines() == [
        ("History of Hemoglobin A1c/Hemoglobin.total in Blood (%) for this patient: "
         "3 readings from 2022-03-01 to 2024-03-05."),
        f"2022-03-01: 6.1 % [Observation/{rosa(20)}]",
        f"2023-03-02: 6.4 % [Observation/{rosa(21)}]",
        f"2024-03-05: 6.8 % [Observation/{rosa(22)}]",
    ]


def test_two_readings_make_a_history_and_one_does_not(chunks: dict[str, dict]) -> None:
    # Tom's two eGFR readings get a history; Rosa's one blood pressure panel doesn't (that's
    # her only series above)
    series = [c for c in chunks.values() if c["resource_type"] == "ObservationSeries"]

    assert [c["source_ids"] for c in series if c["patient_id"] == TOM] == [[tom(20), tom(21)]]
    assert not [c for c in series if "Blood Pressure" in c["text"]]


def test_images_are_described_never_embedded(chunks: dict[str, dict]) -> None:
    payloads = [resource(rosa(33))["presentedForm"][0]["data"], resource(rosa(34))["content"]["data"]]
    text = "\n".join(c["text"] for c in chunks.values())

    assert chunks[rosa(33)]["text"] == "DiagnosticReport on 2024-03-05: XR Chest 2V, embedded image/png attachment"
    assert chunks[rosa(34)]["text"] == "Media on 2024-03-05: Digital Radiography, embedded image/jpeg attachment"
    assert not [p for p in payloads if p[:12] in text]


def test_a_linked_file_is_described_by_its_address(chunks: dict[str, dict]) -> None:
    assert chunks[tom(51)]["text"] == ("DocumentReference on 2024-11-20: Diagnostic imaging study, linked file "
                                       "https://example.org/fixture/head-ct.dcm (application/dicom)")


def test_the_chunk_file_has_every_patient_and_the_dataset_and_a_manifest(tmp_path: Path) -> None:
    path = build_chunks(FIXTURE_DIR, tmp_path, "fixture")

    written = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert {c["patient_id"] for c in written} == {ROSA, TOM}        # the shared bundles give none
    assert {c["dataset"] for c in written} == {"fixture"}
    assert len({c["id"] for c in written}) == len(written)
    assert (manifest["dataset"], manifest["patients"], manifest["chunks"]) == ("fixture", 2, len(written))
    assert sum(manifest["by_type"].values()) == len(written)


def test_excluded_bundles_are_left_out(tmp_path: Path) -> None:
    # The loader's failures: chunks of a patient HAPI doesn't hold could not be opened
    path = build_chunks(FIXTURE_DIR, tmp_path, "fixture", exclude={ROSA_FILE.name})

    written = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert {c["patient_id"] for c in written} == {TOM}
