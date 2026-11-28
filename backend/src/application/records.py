"""A patient's records on the HAPI server, for the API: the patient list, one patient's label,
and pages of records rendered as one line each (the text the chunker writes for the index).

Read from HAPI, not from the index, so logging in and browsing need no data in ehr_db.
"""
import re
from dataclasses import dataclass

from application import wiring
from domains.observability import ClassifiedError, ErrorClass
from ingestion.chunker import get_date, render
from ingestion.ports import FhirError

PAGE_SIZE = 50   # records per page of /me/records

# The record types /me/records serves, each with the FHIR search parameter that sorts it
# newest first (types differ: Condition has no `date` parameter)
BROWSABLE_TYPES: dict[str, str] = {
    "Condition": "-onset-date",
    "Observation": "-date",
    "Encounter": "-date",
    "MedicationRequest": "-authoredon",
    "Procedure": "-date",
    "Immunization": "-date",
    "AllergyIntolerance": "-date",
    "CarePlan": "-date",
    "ImagingStudy": "-started",
    "DiagnosticReport": "-date",
    "DocumentReference": "-date",
}

PATIENT_ELEMENTS = "name,gender,birthDate,deceasedDateTime"   # all render() reads for the label
PATIENTS_PER_REQUEST = 200   # HAPI may send fewer; list_patients() follows the next links
FHIR_ID = re.compile(r"[A-Za-z0-9\-.]{1,64}")   # FHIR R4 id syntax


class RecordsUnavailableError(ClassifiedError):
    """HAPI could not be reached or answered with an error."""

    error_class = ErrorClass.HAPI_UNAVAILABLE


@dataclass(frozen=True)
class RecordLine:
    id: str            # "Observation/123", as the chat cites it
    date: str | None   # YYYY-MM-DD, or None when the record has no date
    text: str          # one readable line, from ingestion.chunker.render()


def list_patients() -> list[tuple[str, str]]:
    """(patient_id, label) for every Patient on the HAPI server, sorted by label.

    The label is "Name, gender ..., born ...", as the patient list showed before.
    """
    client = wiring.api_hapi_client()
    patients = []
    try:
        # fresh: a patient who just signed up must be in the list, not a minute later
        bundle = client.search("Patient", {"_elements": PATIENT_ELEMENTS, "_count": PATIENTS_PER_REQUEST},
                               fresh=True)
        while bundle is not None:
            patients += [(r["id"], label_of(r)) for r in _resources(bundle, "Patient")]
            bundle = client.next_page(bundle)
    except FhirError as error:
        raise RecordsUnavailableError(str(error)) from error
    return sorted(patients, key=lambda p: (p[1], p[0]))


def patient_label(patient_id: str) -> str | None:
    """The patient's label, or None when HAPI has no such Patient."""
    if not FHIR_ID.fullmatch(patient_id):   # it goes into the URL path, so "" or "x/_history" must not
        return None
    try:
        patient = wiring.api_hapi_client().read("Patient", patient_id)
    except FhirError as error:
        raise RecordsUnavailableError(str(error)) from error
    return label_of(patient) if patient is not None else None


def record_page(patient_id: str, resource_type: str, offset: int = 0) -> list[RecordLine]:
    """Up to PAGE_SIZE records of one type for one patient, newest first, skipping `offset`.

    resource_type must be a key of BROWSABLE_TYPES.
    """
    if resource_type not in BROWSABLE_TYPES:
        raise ValueError(f"not a browsable record type: {resource_type!r}")
    if offset < 0:
        raise ValueError(f"offset must be 0 or more, not {offset}")
    # Each page is a new query, and many records share a timestamp (one visit's labs), so
    # without the _id tiebreak HAPI may order ties differently per page and repeat records.
    params = {"patient": patient_id, "_sort": f"{BROWSABLE_TYPES[resource_type]},_id",
              "_count": PAGE_SIZE, "_offset": offset}
    try:
        # fresh: records uploaded a moment ago must show, not after HAPI's one-minute search cache
        bundle = wiring.api_hapi_client().search(resource_type, params, fresh=True)
    except FhirError as error:
        raise RecordsUnavailableError(str(error)) from error
    return [RecordLine(id=f"{resource_type}/{r['id']}", date=get_date(r) or None, text=render(r))
            for r in _resources(bundle, resource_type)]


def _resources(bundle: dict, resource_type: str) -> list[dict]:
    """The matches in a searchset Bundle, without the OperationOutcome HAPI may add."""
    return [e["resource"] for e in bundle.get("entry", [])
            if e.get("resource", {}).get("resourceType") == resource_type]


def label_of(patient: dict) -> str:
    """A Patient resource's label, "Name, gender ..., born ...", as login and the patient list show it."""
    return render(patient).removeprefix("Patient: ")
