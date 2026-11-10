"""Login without a password: a patient types their patient ID, an admin picks any patient.

Both get a session token for that one patient (application/sessions.py); the role only labels
the session, and the RAG routes accept admin sessions only. The patients are those on the HAPI
server, so logging in needs no data in the vector index.
"""
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field, field_validator

from application import records, sessions, telemetry

router = APIRouter(prefix="/auth", tags=["Auth"])

_HAPI_DOWN = "The patient records are unavailable (is HAPI running?)."


class PatientOption(BaseModel):
    patient_id: str
    label: str


class LoginRequest(BaseModel):
    role: Literal["patient", "admin"]
    patient_id: str = Field(min_length=1)

    @field_validator("patient_id")
    @classmethod
    def strip_patient_id(cls, value: str) -> str:
        stripped = value.strip()   # a pasted ID often carries a space or a newline
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class LoginResponse(BaseModel):
    token: str          # send it back in the X-MAP-Session header
    expires_at: datetime
    role: str
    patient_id: str
    label: str


@router.get("/patients", response_model=list[PatientOption])
def list_patients() -> list[PatientOption]:
    """Every patient on the HAPI server, sorted by label, for the admin's patient picker. No token needed."""
    try:
        patients = records.list_patients()
    except records.RecordsUnavailableError as error:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_HAPI_DOWN) from error
    return [PatientOption(patient_id=patient_id, label=label) for patient_id, label in patients]


@router.post("/login", response_model=LoginResponse)
def login(request: LoginRequest) -> LoginResponse:
    """A session token for one patient, valid for 8 hours."""
    telemetry.bind_patient(request.patient_id)
    try:
        # None also for an ID that is not FHIR id syntax, which never reaches HAPI's URLs
        label = records.patient_label(request.patient_id)
    except records.RecordsUnavailableError as error:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_HAPI_DOWN) from error
    if label is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such patient.")
    token, session = sessions.issue(request.role, request.patient_id)
    return LoginResponse(token=token, expires_at=session.expires_at, role=session.role,
                         patient_id=session.patient_id, label=label)
