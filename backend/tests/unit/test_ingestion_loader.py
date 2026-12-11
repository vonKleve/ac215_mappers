"""Loading the ingestion fixture into a fake HAPI that applies each transaction as the server does
(ingestion_fixture.FakeHapi): IDs, references, the records left out, reruns and refusals.
Choosing patients (--patients) and the pointing of NPI references on their own are tested in
test_patient_selection.py."""
import copy
import json
from pathlib import Path

import pytest

from ingestion.fhir_loader import SKIP_TYPES, load_directory, to_upsert_transaction
from ingestion.ports import FhirError
from ingestion_fixture import (CLINIC, CLINIC_LOCATION, DOCTOR, DOCTOR_NPI, FIXTURE_DIR, ROSA, ROSA_FILE,
                               SHARED_FILES, TOM, TOM_FILE, FakeHapi, fixture_resources, references, rosa)

PATIENT_FILES = sorted([ROSA_FILE.name, TOM_FILE.name])


def test_every_record_is_stored_under_its_synthea_id() -> None:
    hapi = FakeHapi()

    report = load_directory(hapi, FIXTURE_DIR)

    kept = {(r["resourceType"], r["id"]) for r in fixture_resources() if r["resourceType"] not in SKIP_TYPES}
    assert set(hapi.records) == kept
    assert sorted(report.loaded) == sorted(SHARED_FILES + PATIENT_FILES)
    assert not report.failed and not report.skipped


def test_every_reference_ends_up_as_type_and_synthea_id() -> None:
    # Synthea writes urn:uuid:<id> for the bundle's own records and Type?identifier=... for the
    # clinic's; once loaded, each is Type/<id>, so a citation opens the same record in HAPI
    hapi = FakeHapi()

    load_directory(hapi, FIXTURE_DIR)

    stored = list(references(list(hapi.records.values())))
    assert len(stored) > 40
    assert all(tuple(ref.split("/")) in hapi.records for ref in stored)
    visit = hapi.records[("Encounter", rosa(3))]
    assert visit["subject"]["reference"] == f"Patient/{ROSA}"
    assert visit["participant"][0]["individual"]["reference"] == f"Practitioner/{DOCTOR}"
    assert visit["serviceProvider"]["reference"] == f"Organization/{CLINIC}"
    assert visit["location"][0]["location"]["reference"] == f"Location/{CLINIC_LOCATION}"
    assert hapi.records[("Observation", rosa(22))]["encounter"]["reference"] == f"Encounter/{rosa(3)}"


def test_billing_and_audit_records_are_never_sent() -> None:
    hapi = FakeHapi()

    load_directory(hapi, FIXTURE_DIR)

    sent = {e["resource"]["resourceType"] for tx in hapi.transactions for e in tx["entry"]}
    assert SKIP_TYPES <= {r["resourceType"] for r in fixture_resources()}   # the fixture has all three
    assert not SKIP_TYPES & sent


def test_a_rerun_skips_the_patients_already_loaded() -> None:
    hapi = FakeHapi()
    load_directory(hapi, FIXTURE_DIR)
    before, sent = copy.deepcopy(hapi.records), len(hapi.transactions)

    report = load_directory(hapi, FIXTURE_DIR)

    assert sorted(report.skipped) == PATIENT_FILES
    assert sorted(report.loaded) == sorted(SHARED_FILES)     # no Patient in them: sent again, unchanged
    assert hapi.records == before
    resent = {e["resource"]["resourceType"] for tx in hapi.transactions[sent:] for e in tx["entry"]}
    assert "Patient" not in resent


def test_force_sends_the_patients_again() -> None:
    hapi = FakeHapi()
    load_directory(hapi, FIXTURE_DIR)

    report = load_directory(hapi, FIXTURE_DIR, force=True)

    assert sorted(report.loaded) == sorted(SHARED_FILES + PATIENT_FILES)


def test_a_refused_bundle_is_reported_and_the_next_one_still_loads() -> None:
    hapi = FakeHapi(refuse_patients={ROSA})

    report = load_directory(hapi, FIXTURE_DIR)

    assert list(report.failed) == [ROSA_FILE.name]
    assert "HTTP 422" in report.failed[ROSA_FILE.name]
    assert ("Patient", TOM) in hapi.records
    assert ("Patient", ROSA) not in hapi.records
    assert not [key for key in hapi.records if key[1].startswith("a0000000")]   # nothing of Rosa's


def copy_as_another_synthea_run(folder: Path) -> Path:
    """The fixture as another Synthea run would write it: other patients, and the same NPI given
    to another practitioner."""
    folder.mkdir()
    for path in FIXTURE_DIR.glob("*.json"):
        text = (path.read_text(encoding="utf-8").replace("a0000000-", "d0000000-")
                .replace("b0000000-", "e0000000-").replace(DOCTOR, OTHER_DOCTOR))
        name = path.name.replace("a0000000-", "d0000000-").replace("b0000000-", "e0000000-")
        (folder / name).write_text(text, encoding="utf-8")
    return folder


OTHER_DOCTOR = "f0000000-0000-4000-8000-000000000010"


def test_two_synthea_runs_that_reuse_an_npi_share_one_server(tmp_path: Path) -> None:
    second = copy_as_another_synthea_run(tmp_path / "fhir")
    hapi = FakeHapi()
    load_directory(hapi, FIXTURE_DIR)

    report = load_directory(hapi, second)

    assert not report.failed
    holders = [i for (t, i), r in hapi.records.items()
               if t == "Practitioner" and r["identifier"][0]["value"] == DOCTOR_NPI]
    assert sorted(holders) == sorted([DOCTOR, OTHER_DOCTOR])
    visit = hapi.records[("Encounter", rosa(3).replace("a0000000-", "d0000000-"))]
    assert visit["participant"][0]["individual"]["reference"] == f"Practitioner/{OTHER_DOCTOR}"
    # Left to the server's search, the same NPI now matches two practitioners
    bundle = json.loads(next(second.glob("d0000000-*.json")).read_text(encoding="utf-8"))
    with pytest.raises(FhirError, match="412"):
        hapi.transaction(to_upsert_transaction(bundle))
