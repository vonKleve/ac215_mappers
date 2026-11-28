"""A patient's uploaded FHIR JSON files: load one, list them, delete one.

Loading: prepare the file (ingestion/fhir_upload.py), load it into HAPI in one transaction (a
failure loads nothing), keep the original file, record the upload, then re-index the patient.
Deleting: remove the upload's resources from HAPI (found by their upload tag) in one transaction,
then its file and its row, then re-index.

Only the upload ID, format, size and resource counts are logged, never record content or the
file name (which may hold a name).
"""
import json
import logging
import re
import uuid
from dataclasses import dataclass

from application import records, wiring
from application.rag_config import RAGSettings
from application.reindex import reindex_patient
from domains.observability import ClassifiedError, ErrorClass, log_event, record_failure
from ingestion.fhir_upload import UPLOAD_TAG_SYSTEM, UploadError, prepare_upload
from ingestion.ports import FhirError

MAX_BYTES = 10 * 1024 * 1024
CONTENT_TYPES = frozenset({"application/fhir+json", "application/json"})
SEARCH_PAGE = 500
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")

logger = logging.getLogger("map.uploads")


class UploadRejectedError(ClassifiedError):
    """The caller's file can't be loaded. `status_code` and the message are safe to show."""

    error_class = ErrorClass.UPLOAD_REJECTED

    def __init__(self, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.status_code = status_code


class UploadNotFoundError(LookupError):
    """No upload with this ID for this patient."""


@dataclass(frozen=True)
class UploadResult:
    upload_id: str
    file_name: str
    status: str
    loaded: dict[str, int]
    skipped: dict[str, int]


def safe_file_name(file_name: str | None) -> str:
    """A file name fit for an object name and for display: no folders, odd characters or length."""
    name = (file_name or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = _UNSAFE.sub("_", name).strip("._")[:120]
    return name or "upload.json"


def upload(patient_id: str, data: bytes, file_name: str | None, content_type: str) -> UploadResult:
    """Load one FHIR JSON file into the patient's record. Raises UploadRejectedError for a bad
    file, records.RecordsUnavailableError when HAPI fails."""
    if len(data) > MAX_BYTES:
        raise UploadRejectedError("The file is larger than 10 MB.", status_code=413)
    try:
        body = json.loads(data)
    except (ValueError, UnicodeDecodeError) as error:
        raise UploadRejectedError("The file is not JSON.") from error
    upload_id, name = str(uuid.uuid4()), safe_file_name(file_name)
    try:
        prepared = prepare_upload(body, patient_id, upload_id)
    except UploadError as error:
        raise UploadRejectedError(str(error)) from error

    settings = RAGSettings.from_env()
    uploads_store = wiring.api_uploads_store(settings)
    try:
        wiring.api_upload_hapi_client().transaction(prepared.transaction)
    except FhirError as error:
        _record_failed_upload(uploads_store, upload_id, patient_id, name, prepared.format)
        if str(error).startswith("HTTP 4"):
            raise UploadRejectedError("The record server refused this file.") from error
        raise records.RecordsUnavailableError(str(error)) from error

    _keep_file(f"patients/{patient_id}/{upload_id}/{name}", data, content_type)
    uploads_store.add(upload_id, patient_id, name, prepared.format, "loaded", prepared.loaded)
    _reindex(patient_id)
    log_event(logger, logging.INFO, "upload_loaded", "upload loaded", upload_id=upload_id,
              format=prepared.format, bytes=len(data), resources=sum(prepared.loaded.values()),
              skipped=sum(prepared.skipped.values()))
    return UploadResult(upload_id=upload_id, file_name=name, status="loaded",
                        loaded=dict(prepared.loaded), skipped=dict(prepared.skipped))


def list_uploads(patient_id: str):
    return wiring.api_uploads_store(RAGSettings.from_env()).list(patient_id)


def delete(patient_id: str, upload_id: str) -> int:
    """Remove an upload: its resources from HAPI, its file, its row. Returns how many resources
    were deleted. Raises UploadNotFoundError if it is not this patient's upload."""
    try:
        uuid.UUID(upload_id)
    except ValueError as error:
        raise UploadNotFoundError(upload_id) from error
    uploads_store = wiring.api_uploads_store(RAGSettings.from_env())
    record = uploads_store.get(upload_id, patient_id)
    if record is None:
        raise UploadNotFoundError(upload_id)

    client = wiring.api_upload_hapi_client()
    try:
        references = _tagged(client, upload_id, record.by_type)
        if references:
            # One transaction, so resources that point at each other go together
            client.transaction({"resourceType": "Bundle", "type": "transaction",
                                "entry": [{"request": {"method": "DELETE", "url": ref}} for ref in references]})
    except FhirError as error:
        raise records.RecordsUnavailableError(str(error)) from error

    try:
        wiring.api_upload_files().delete_prefix(f"patients/{patient_id}/{upload_id}/")
    except Exception as error:   # noqa: BLE001 - the record is gone from HAPI; a stray file is only logged
        record_failure(ErrorClass.INTERNAL, level="tool", component=f"{__name__}.delete", error=error)
    uploads_store.delete(upload_id)
    _reindex(patient_id)
    log_event(logger, logging.INFO, "upload_deleted", "upload deleted", upload_id=upload_id,
              resources=len(references))
    return len(references)


def _tagged(client, upload_id: str, types) -> list[str]:
    """Type/<id> of every resource carrying this upload's tag, in the types the upload loaded."""
    references = []
    for resource_type in sorted(types):
        bundle = client.search(resource_type, {"_tag": f"{UPLOAD_TAG_SYSTEM}|{upload_id}", "_elements": "id",
                                               "_count": SEARCH_PAGE}, fresh=True)
        while bundle is not None:
            references += [f"{resource_type}/{e['resource']['id']}" for e in bundle.get("entry", [])
                           if e.get("resource", {}).get("resourceType") == resource_type]
            bundle = client.next_page(bundle)
    return references


def _record_failed_upload(uploads_store, upload_id: str, patient_id: str, name: str, format_: str) -> None:
    """The failed upload's row, so the patient sees it in the list. Never hides HAPI's error."""
    try:
        uploads_store.add(upload_id, patient_id, name, format_, "failed", {})
    except Exception as error:   # noqa: BLE001
        record_failure(ErrorClass.DATABASE_ERROR, level="tool", component=f"{__name__}.upload", error=error)


def _keep_file(name: str, data: bytes, content_type: str) -> None:
    """Keep the original file. A failure is recorded; the records are already loaded."""
    try:
        wiring.api_upload_files().put(name, data, content_type)
    except Exception as error:   # noqa: BLE001
        record_failure(ErrorClass.INTERNAL, level="tool", component=f"{__name__}.keep_file", error=error)


def _reindex(patient_id: str) -> None:
    """Re-index after a change. A failure is recorded: HAPI has the records, and the chat falls
    back to its FHIR tool, so the upload or delete itself stands."""
    try:
        report = reindex_patient(patient_id)
    except Exception as error:   # noqa: BLE001
        record_failure(getattr(error, "error_class", ErrorClass.INTERNAL), level="tool",
                       component=f"{__name__}.reindex", error=error)
        return
    log_event(logger, logging.INFO, "patient_reindexed", "patient re-indexed", added=report.added,
              changed=report.changed, removed=report.removed, unchanged=report.unchanged)

