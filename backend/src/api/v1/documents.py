"""The signed-in patient's uploaded FHIR JSON files: upload, list, delete.

The patient always comes from the session token, never from the request. The upload body is the
FHIR JSON itself (a Bundle or one resource), sent as application/fhir+json or application/json.
"""
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request, Response, status
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from api.dependencies import get_session
from api.observability import RequestFailure
from application import records, telemetry, uploads
from application.sessions import Session
from domains.observability import ErrorClass

router = APIRouter(prefix="/me/documents", tags=["Me"])

_NOT_FOUND = "No such upload."


class UploadResponse(BaseModel):
    upload_id: str
    file_name: str
    status: str                 # "loaded"
    loaded: dict[str, int]      # resource type -> resources loaded
    skipped: dict[str, int]     # resource type -> resources left out (Patient, Claim, ...)


class UploadItem(BaseModel):
    upload_id: str
    file_name: str
    created_at: datetime
    status: str                 # "loaded" or "failed"
    resources: int


def _content_type(request: Request) -> str:
    return request.headers.get("content-type", "").split(";")[0].strip().lower()


async def _read_body(request: Request) -> bytes:
    """The body, refused with 413 as soon as it passes the limit, whatever Content-Length says."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > uploads.MAX_BYTES:
        raise RequestFailure(ErrorClass.UPLOAD_REJECTED, detail="The file is larger than 10 MB.", status_code=413)
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > uploads.MAX_BYTES:
            raise RequestFailure(ErrorClass.UPLOAD_REJECTED, detail="The file is larger than 10 MB.",
                                 status_code=413)
    return bytes(body)


@router.post("", response_model=UploadResponse, status_code=status.HTTP_201_CREATED,
             openapi_extra={"requestBody": {"required": True, "content": {
                 "application/fhir+json": {"schema": {"type": "object"}},
                 "application/json": {"schema": {"type": "object"}}}}})
async def upload_document(
    request: Request,
    file_name: str | None = Query(default=None, max_length=255, description="Shown in the list of uploads."),
    session: Session = Depends(get_session),
) -> UploadResponse:
    """Load one FHIR JSON file (a Bundle or one resource) into the signed-in patient's record."""
    telemetry.bind_patient(session.patient_id)
    content_type = _content_type(request)
    if content_type not in uploads.CONTENT_TYPES:
        raise RequestFailure(ErrorClass.UPLOAD_REJECTED, status_code=415,
                             detail="Send the file as application/fhir+json or application/json.")
    data = await _read_body(request)
    try:
        # Blocking work (HAPI, the index, the embedding model): off the event loop
        result = await run_in_threadpool(uploads.upload, session.patient_id, data, file_name, content_type)
    except uploads.UploadRejectedError as error:
        raise RequestFailure(error.error_class, detail=str(error), status_code=error.status_code) from error
    except records.RecordsUnavailableError as error:
        raise RequestFailure(error.error_class) from error
    return UploadResponse(upload_id=result.upload_id, file_name=result.file_name, status=result.status,
                          loaded=result.loaded, skipped=result.skipped)


@router.get("", response_model=list[UploadItem])
def list_documents(session: Session = Depends(get_session)) -> list[UploadItem]:
    """The signed-in patient's uploads, newest first."""
    telemetry.bind_patient(session.patient_id)
    return [UploadItem(upload_id=u.upload_id, file_name=u.file_name, created_at=u.created_at,
                       status=u.status, resources=u.resources)
            for u in uploads.list_uploads(session.patient_id)]


@router.delete("/{upload_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_document(upload_id: str, session: Session = Depends(get_session)) -> Response:
    """Remove an upload: its records from HAPI and the index, its file, and its entry in the list."""
    telemetry.bind_patient(session.patient_id)
    try:
        uploads.delete(session.patient_id, upload_id)
    except uploads.UploadNotFoundError as error:
        raise RequestFailure(ErrorClass.UPLOAD_REJECTED, detail=_NOT_FOUND, status_code=404) from error
    except records.RecordsUnavailableError as error:
        raise RequestFailure(error.error_class) from error
    return Response(status_code=status.HTTP_204_NO_CONTENT)
