"""Sign-up: a visitor creates a patient, and the chat knows when that patient has no records yet.

The visitor's password is stored first, as a hash (application/passwords.py). The new Patient
goes to HAPI under a random UUID (PUT), never HAPI's own sequential IDs, which anyone could guess. Its Patient chunk goes to the index at once, in the dataset the record search
reads, so search works from the first question.

Privacy: the password goes into its hash only. The name and birth date go to HAPI and to the
chunk only. Logs and spans get the patient's pseudonym (telemetry.bind_patient), never the name,
birth date or raw ID.
"""
import uuid
from datetime import date

import psycopg

from adapters.store.ingestion_adapter import database_error
from application import passwords, records, telemetry, wiring
from application.rag_config import RAGSettings
from domains.observability import ClassifiedError, ErrorClass, record_failure
from domains.retrieval.chunks import Chunk
from domains.retrieval.errors import ConfigurationError
from ingestion.chunker import chunk, get_date, render
from ingestion.ports import FhirError

# Marks a Patient created through sign-up, to tell it from the Synthea patients
SIGN_UP_TAG = {"system": "urn:map:source", "code": "sign-up", "display": "Created through sign-up"}
GENDERS = ("male", "female", "other", "unknown")   # FHIR R4 AdministrativeGender


class PatientRejectedError(ClassifiedError):
    """HAPI refused the new Patient (4xx)."""

    error_class = ErrorClass.HAPI_REJECTED


def new_patient_resource(patient_id: str, given: str, family: str, birth_date: date, gender: str) -> dict:
    """The FHIR Patient that sign-up stores. The input is already validated by the API."""
    return {
        "resourceType": "Patient",
        "id": patient_id,
        "meta": {"tag": [SIGN_UP_TAG]},
        "name": [{"use": "official", "given": [given], "family": family}],
        "gender": gender,
        "birthDate": birth_date.isoformat(),
    }


def is_sign_up(patient: dict) -> bool:
    return any(tag.get("system") == SIGN_UP_TAG["system"] and tag.get("code") == SIGN_UP_TAG["code"]
               for tag in (patient.get("meta") or {}).get("tag", []))


def create_patient(given: str, family: str, birth_date: date, gender: str,
                   password: str) -> tuple[str, str]:
    """Store the password's hash, create the patient in HAPI and index its Patient chunk.
    Returns (patient_id, label).

    The hash goes first, so every new patient has its own password and never falls back to the demo
    one. If HAPI then fails, the hash stays: the random ID belongs to no one, and if HAPI stored the
    patient after all (a timeout after the write), that patient still needs the visitor's password.

    Raises DatabaseUnavailableError when the hash can't be stored, records.RecordsUnavailableError
    when HAPI can't be reached, PatientRejectedError when it refuses the resource. A failure to
    index is recorded but does not fail the sign-up: HAPI holds the patient, so login works, and the chat falls back to its FHIR tool when the search is empty.
    """
    patient_id = str(uuid.uuid4())
    # From here on, the span and log lines of this request show the pseudonym, not the ID
    telemetry.bind_patient(patient_id)
    resource = new_patient_resource(patient_id, given, family, birth_date, gender)
    passwords.set_patient_password(patient_id, password)
    try:
        stored = wiring.api_hapi_client().update("Patient", patient_id, resource)
    except FhirError as error:
        # The client says "HTTP 4xx" for a refusal; anything else is HAPI being unreachable or failing
        if str(error).startswith("HTTP 4"):
            raise PatientRejectedError(str(error)) from error
        raise records.RecordsUnavailableError(str(error)) from error
    index_patient(stored if stored.get("resourceType") == "Patient" else resource)
    return patient_id, records.label_of(resource)


def patient_chunk(patient: dict, dataset: str) -> Chunk:
    """The Patient chunk, exactly as the ingestion chunker writes it."""
    return Chunk(**chunk(patient["id"], patient["id"], "Patient", get_date(patient), render(patient),
                         [patient["id"]]), dataset=dataset)


def index_patient(patient: dict) -> bool:
    """Embed and store the patient's chunk in the dataset the search reads. False if that failed."""
    try:
        settings = RAGSettings.from_env()
        item = patient_chunk(patient, settings.dataset_id)
        vectors = wiring.api_embedding_backend(settings).embed_documents([item.text])
        wiring.chunk_store(settings).upsert([item], vectors)
    except Exception as error:   # noqa: BLE001 - best effort, see create_patient
        classified = database_error(error) if isinstance(error, psycopg.Error) else error
        error_class = getattr(classified, "error_class", ErrorClass.INTERNAL)
        # "tool" level: a failure the request survives, logged as a warning
        record_failure(error_class, level="tool", component=f"{__name__}.index_patient", error=classified)
        return False
    return True


def has_records(patient_id: str) -> bool:
    """False only for a sign-up patient whose record holds nothing but the Patient itself.

    Synthea patients always have records, so for them this is one read of the Patient. When HAPI
    can't answer, assume there are records and let the chat try.
    """
    try:
        client = wiring.api_hapi_client()
        patient = client.read("Patient", patient_id)
        if patient is None or not is_sign_up(patient):
            return True
        # fresh: right after an upload or a delete, HAPI's cached answer would be out of date
        bundle = client.search(f"Patient/{patient_id}/$everything", {"_count": 2, "_elements": "id"},
                               fresh=True)
    except (FhirError, ConfigurationError):   # unreachable, or no HAPI configured
        return True
    return any(entry.get("resource", {}).get("resourceType") != "Patient" for entry in bundle.get("entry", []))
