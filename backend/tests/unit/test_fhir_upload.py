"""ingestion/fhir_upload.py: what an uploaded file becomes before it reaches HAPI. Pure, no server."""
import uuid

import pytest

from ingestion.fhir_upload import (EXTERNAL_DISPLAY, UPLOAD_TAG_SYSTEM, ForeignPatientError, NotFhirError,
                                   entries_of, prepare_upload)

ME = "session-patient"          # the signed-in patient's ID in MAP
UPLOAD = "11111111-2222-3333-4444-555555555555"
FILE_PATIENT = "p-77"           # the Patient inside the file, from the system it was exported from


def synthea_bundle() -> dict:
    """A small bundle shaped like Synthea's: urn:uuid references, identifier references outside."""
    return {"resourceType": "Bundle", "type": "transaction", "entry": [
        {"fullUrl": f"urn:uuid:{FILE_PATIENT}", "resource": {"resourceType": "Patient", "id": FILE_PATIENT,
                                                            "name": [{"given": ["Ann"], "family": "Doe"}]},
         "request": {"method": "POST", "url": "Patient"}},
        {"fullUrl": "urn:uuid:e-12", "resource": {
            "resourceType": "Encounter", "id": "e-12", "subject": {"reference": f"urn:uuid:{FILE_PATIENT}"},
            "participant": [{"individual": {"reference": "Practitioner?identifier=http://hl7.org/fhir/sid/us-npi|999",
                                            "display": "Dr. Lee"}}],
            "serviceProvider": {"reference": "Organization?identifier=https://github.com/synthetichealth/synthea|abc"}},
         "request": {"method": "POST", "url": "Encounter"}},
        {"fullUrl": "urn:uuid:a1b2c3", "resource": {
            "resourceType": "Observation", "id": "a1b2c3", "status": "final", "code": {"text": "LDL"},
            "subject": {"reference": f"urn:uuid:{FILE_PATIENT}"}, "encounter": {"reference": "urn:uuid:e-12"},
            "meta": {"versionId": "3", "lastUpdated": "2020-01-01T00:00:00Z", "tag": [{"code": "keep-me"}]},
            "valueQuantity": {"value": 120, "unit": "mg/dL"}},
         "request": {"method": "POST", "url": "Observation"}},
        {"fullUrl": "urn:uuid:claim-1", "resource": {"resourceType": "Claim", "id": "claim-1",
                                                     "patient": {"reference": f"urn:uuid:{FILE_PATIENT}"}},
         "request": {"method": "POST", "url": "Claim"}},
        {"fullUrl": "urn:uuid:prov-1", "resource": {"resourceType": "Provenance", "id": "prov-1"},
         "request": {"method": "POST", "url": "Provenance"}},
    ]}


def loaded(prepared) -> dict[str, dict]:
    """resource type -> the one resource of that type in the transaction."""
    return {e["resource"]["resourceType"]: e["resource"] for e in prepared.transaction["entry"]}


# ---------- what counts as FHIR JSON ----------

@pytest.mark.parametrize("body", [[], "text", 3, {}, {"resourceType": ""}, {"resourceType": 5},
                                  {"resourceType": "Bundle", "entry": []},
                                  {"resourceType": "Bundle", "entry": [{"fullUrl": "x"}]},
                                  {"resourceType": "Bundle", "entry": [{"resource": {"id": "no-type"}}]}])
def test_anything_but_a_resource_or_a_bundle_of_resources_is_not_fhir(body: object) -> None:
    with pytest.raises(NotFhirError):
        entries_of(body)


def test_one_resource_is_an_upload_of_its_own() -> None:
    assert entries_of({"resourceType": "Condition", "id": "c"}) == ("resource", [(None, {"resourceType": "Condition",
                                                                                       "id": "c"})])


# ---------- the patient ----------

def test_the_files_patient_is_not_loaded_and_its_references_point_at_the_session_patient() -> None:
    prepared = prepare_upload(synthea_bundle(), ME, UPLOAD)

    resources = loaded(prepared)
    assert "Patient" not in resources
    assert resources["Observation"]["subject"] == {"reference": f"Patient/{ME}"}
    assert resources["Encounter"]["subject"] == {"reference": f"Patient/{ME}"}
    assert prepared.skipped["Patient"] == 1


def test_a_reference_to_another_patient_refuses_the_file() -> None:
    bundle = synthea_bundle()
    bundle["entry"][2]["resource"]["performer"] = [{"reference": "Patient/someone-else"}]

    with pytest.raises(ForeignPatientError):
        prepare_upload(bundle, ME, UPLOAD)


@pytest.mark.parametrize("reference", ["Patient/x", "Patient?identifier=a|b", "http://other/fhir/Patient/x"])
def test_a_single_resource_about_another_patient_is_refused(reference: str) -> None:
    with pytest.raises(ForeignPatientError):
        prepare_upload({"resourceType": "Condition", "subject": {"reference": reference}}, ME, UPLOAD)


def test_two_patients_in_one_file_are_refused() -> None:
    bundle = synthea_bundle()
    bundle["entry"].append({"resource": {"resourceType": "Patient", "id": "p-2"}})

    with pytest.raises(ForeignPatientError):
        prepare_upload(bundle, ME, UPLOAD)


def test_a_reference_to_the_session_patient_by_their_map_id_is_kept() -> None:
    prepared = prepare_upload({"resourceType": "Condition", "subject": {"reference": f"Patient/{ME}"}}, ME, UPLOAD)

    assert loaded(prepared)["Condition"]["subject"] == {"reference": f"Patient/{ME}"}


def test_a_resource_without_a_patient_gets_the_session_patient() -> None:
    prepared = prepare_upload({"resourceType": "Immunization", "vaccineCode": {"text": "flu"}}, ME, UPLOAD)

    assert loaded(prepared)["Immunization"]["patient"] == {"reference": f"Patient/{ME}"}
    assert prepared.format == "resource"


# ---------- new IDs and references ----------

def test_every_resource_gets_a_new_uuid_and_references_inside_the_file_follow() -> None:
    prepared = prepare_upload(synthea_bundle(), ME, UPLOAD)

    resources = loaded(prepared)
    encounter, observation = resources["Encounter"], resources["Observation"]
    for resource in (encounter, observation):
        assert uuid.UUID(resource["id"]).version == 4
    assert encounter["id"] != "e-12" and observation["id"] != "a1b2c3"
    assert observation["encounter"] == {"reference": f"Encounter/{encounter['id']}"}
    # HAPI stores them under exactly these IDs
    requests = {e["request"]["url"] for e in prepared.transaction["entry"]}
    assert requests == {f"Encounter/{encounter['id']}", f"Observation/{observation['id']}"}
    assert {e["request"]["method"] for e in prepared.transaction["entry"]} == {"PUT"}
    assert prepared.transaction["type"] == "transaction"


def test_two_uploads_of_one_file_get_different_ids() -> None:
    first = loaded(prepare_upload(synthea_bundle(), ME, UPLOAD))["Observation"]["id"]
    second = loaded(prepare_upload(synthea_bundle(), ME, UPLOAD))["Observation"]["id"]

    assert first != second


def test_references_outside_the_file_keep_only_their_display_text() -> None:
    encounter = loaded(prepare_upload(synthea_bundle(), ME, UPLOAD))["Encounter"]

    assert encounter["participant"][0]["individual"] == {"display": "Dr. Lee"}
    assert encounter["serviceProvider"] == {"display": EXTERNAL_DISPLAY}


def test_relative_references_and_contained_references_are_handled() -> None:
    bundle = {"resourceType": "Bundle", "entry": [
        {"resource": {"resourceType": "Encounter", "id": "7"}},
        {"resource": {"resourceType": "Condition", "id": "8", "encounter": {"reference": "Encounter/7"},
                      "contained": [{"resourceType": "Medication", "id": "m"}],
                      "evidence": [{"detail": [{"reference": "#m"}]}]}},
    ]}

    resources = loaded(prepare_upload(bundle, ME, UPLOAD))

    assert resources["Condition"]["encounter"] == {"reference": f"Encounter/{resources['Encounter']['id']}"}
    assert resources["Condition"]["evidence"][0]["detail"][0] == {"reference": "#m"}


def test_billing_and_audit_records_are_skipped_as_ingestion_skips_them() -> None:
    prepared = prepare_upload(synthea_bundle(), ME, UPLOAD)

    assert dict(prepared.loaded) == {"Encounter": 1, "Observation": 1}
    assert dict(prepared.skipped) == {"Patient": 1, "Claim": 1, "Provenance": 1}


def test_every_loaded_resource_carries_the_upload_tag_and_no_old_version() -> None:
    observation = loaded(prepare_upload(synthea_bundle(), ME, UPLOAD))["Observation"]

    assert observation["meta"]["tag"] == [{"code": "keep-me"}, {"system": UPLOAD_TAG_SYSTEM, "code": UPLOAD}]
    assert "versionId" not in observation["meta"] and "lastUpdated" not in observation["meta"]


def test_the_uploaded_body_is_not_changed() -> None:
    bundle = synthea_bundle()
    before = repr(bundle)

    prepare_upload(bundle, ME, UPLOAD)

    assert repr(bundle) == before
