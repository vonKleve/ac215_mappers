"""Prepare a patient's uploaded FHIR JSON for HAPI: pure functions, no server, no database.

An upload is one FHIR Bundle or one resource. It may hold the patient's own Patient resource,
which is not loaded: the data belongs to the signed-in patient, so every reference to that
Patient is pointed at the session's patient. A reference to any other patient refuses the file.

Every loaded resource gets a new UUID, because HAPI stores by ID and a reused ID would replace
another patient's record. References inside the file follow the new IDs. References to anything
outside the file (a practitioner, a hospital) keep only their display text: in our HAPI an
identifier search can match several records, which fails the whole transaction.

Each resource is tagged with the upload ID, so deleting the upload finds exactly its resources.
"""
import copy
import uuid
from collections import Counter
from dataclasses import dataclass, field

from ingestion.fhir_loader import SKIP_TYPES, to_upsert_transaction

UPLOAD_TAG_SYSTEM = "urn:map:upload"
EXTERNAL_DISPLAY = "Not part of the upload"   # for an outside reference that had no display text

# Where a resource names its patient. A resource uploaded without one gets the session's patient
# there, so the patient's searches (patient=<id>) find it.
PATIENT_FIELD = {
    "AllergyIntolerance": "patient", "Immunization": "patient",
    **{t: "subject" for t in ("CarePlan", "CareTeam", "Condition", "DiagnosticReport", "DocumentReference",
                              "Encounter", "ImagingStudy", "MedicationRequest", "Observation", "Procedure")},
}


class UploadError(ValueError):
    """The file can't be loaded. The message is safe to show: it names no record content."""


class NotFhirError(UploadError):
    """Not FHIR JSON: not an object with a resourceType, or a Bundle without resources."""


class ForeignPatientError(UploadError):
    """The file holds or refers to a patient other than the signed-in one."""


@dataclass
class PreparedUpload:
    transaction: dict                                    # a transaction Bundle for HAPI
    loaded: Counter = field(default_factory=Counter)     # resource type -> number loaded
    skipped: Counter = field(default_factory=Counter)    # resource type -> number left out
    format: str = "bundle"                               # "bundle" or "resource"


def upload_tag(upload_id: str) -> dict:
    return {"system": UPLOAD_TAG_SYSTEM, "code": upload_id}


def entries_of(body: object) -> tuple[str, list[tuple[str | None, dict]]]:
    """("bundle" or "resource", [(fullUrl or None, resource)]). Raises NotFhirError."""
    if not isinstance(body, dict) or not isinstance(body.get("resourceType"), str) or not body["resourceType"]:
        raise NotFhirError("The file is not FHIR JSON: it needs a resourceType.")
    if body["resourceType"] != "Bundle":
        return "resource", [(None, body)]
    entries = []
    for entry in body.get("entry") or []:
        resource = entry.get("resource") if isinstance(entry, dict) else None
        if not isinstance(resource, dict) or not isinstance(resource.get("resourceType"), str):
            raise NotFhirError("Every entry of the Bundle needs a resource with a resourceType.")
        entries.append((entry.get("fullUrl"), resource))
    if not entries:
        raise NotFhirError("The Bundle holds no resources.")
    return "bundle", entries


def _keys(full_url: str | None, resource: dict) -> set[str]:
    """Every way a reference in the file may name this resource."""
    keys = {full_url} if full_url else set()
    if resource.get("id"):
        keys |= {f"urn:uuid:{resource['id']}", f"{resource['resourceType']}/{resource['id']}"}
    return keys


def prepare_upload(body: object, patient_id: str, upload_id: str) -> PreparedUpload:
    """The transaction that loads `body` for `patient_id`. Raises NotFhirError or ForeignPatientError."""
    format_, entries = entries_of(body)
    patients = [(url, r) for url, r in entries if r["resourceType"] == "Patient"]
    if len(patients) > 1:
        raise ForeignPatientError("The file holds more than one patient.")
    own_patient = _keys(*patients[0]) if patients else set()
    own_patient.add(f"Patient/{patient_id}")   # the signed-in patient, by their ID in MAP

    prepared = PreparedUpload(transaction={}, format=format_)
    kept: list[tuple[set[str], dict]] = []
    for url, resource in entries:
        rtype = resource["resourceType"]
        if rtype == "Patient" or rtype in SKIP_TYPES:
            prepared.skipped[rtype] += 1
            continue
        kept.append((_keys(url, resource), copy.deepcopy(resource)))

    new_ids = {}
    for keys, resource in kept:
        new_id = str(uuid.uuid4())
        new_ids.update({key: f"{resource['resourceType']}/{new_id}" for key in keys})
        resource["id"] = new_id

    entries_out = []
    for _, resource in kept:
        _rewrite(resource, new_ids, own_patient, patient_id)
        field_name = PATIENT_FIELD.get(resource["resourceType"])
        if field_name and field_name not in resource:
            resource[field_name] = {"reference": f"Patient/{patient_id}"}
        meta = resource.setdefault("meta", {})
        meta.pop("versionId", None)
        meta.pop("lastUpdated", None)
        meta["tag"] = [*meta.get("tag", []), upload_tag(upload_id)]
        prepared.loaded[resource["resourceType"]] += 1
        entries_out.append({"fullUrl": f"urn:uuid:{resource['id']}", "resource": resource,
                            "request": {"method": "POST", "url": resource["resourceType"]}})

    # The loader's own rewrite: POST becomes PUT <Type>/<id>, so HAPI keeps our new IDs
    prepared.transaction = to_upsert_transaction({"resourceType": "Bundle", "type": "transaction",
                                                  "entry": entries_out})
    return prepared


def _rewrite(node: object, new_ids: dict[str, str], own_patient: set[str], patient_id: str) -> None:
    """Point every reference in `node` (in place) at the new IDs, the session's patient, or nothing."""
    if isinstance(node, list):
        for value in node:
            _rewrite(value, new_ids, own_patient, patient_id)
        return
    if not isinstance(node, dict):
        return
    reference = node.get("reference")
    if isinstance(reference, str):
        if reference in new_ids:
            node["reference"] = new_ids[reference]
        elif reference in own_patient:
            node["reference"] = f"Patient/{patient_id}"
        elif _names_a_patient(reference):
            raise ForeignPatientError("The file refers to another patient.")
        elif not reference.startswith("#"):   # "#..." points inside the resource itself
            # Outside the file: keep what a reader sees, drop what HAPI would have to resolve
            del node["reference"]
            node.pop("type", None)
            node.pop("identifier", None)
            if not node.get("display"):
                node["display"] = EXTERNAL_DISPLAY
    for key, value in node.items():
        if key != "reference":
            _rewrite(value, new_ids, own_patient, patient_id)


def _names_a_patient(reference: str) -> bool:
    return reference.startswith(("Patient/", "Patient?")) or "/Patient/" in reference
