"""Login with a password, and the admin's patient picker.

A patient logs in with its patient ID and password; the admin with ADMIN_PASSWORD, as any patient
(application/passwords.py). Both get a session token for that one patient (application/sessions.py);
the role only labels the session, and the RAG routes accept admin sessions only. The admin can
list the patients and switch the session to another one. The patients are those on the HAPI
server, so logging in needs no data in the vector index.

A wrong patient ID and a wrong password get the same 401, so the API does not tell which IDs exist.
Only the admin, who has the password, sees "no such patient".
"""
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StringConstraints, model_validator

from api.dependencies import require_admin
from api.observability import RequestFailure
from application import passwords, records, sessions, telemetry
from application.settings import PASSWORD_MAX_LENGTH
from domains.observability import ErrorClass
from domains.retrieval.errors import DatabaseUnavailableError

router = APIRouter(prefix="/auth", tags=["Auth"])

_HAPI_DOWN = "The patient records are unavailable (is HAPI running?)."


class PatientOption(BaseModel):
    patient_id: str
    label: str


# A pasted ID often carries a space or a newline, so it is stripped; a blank one is refused
PatientId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class LoginRequest(BaseModel):
    role: Literal["patient", "admin"]
    patient_id: PatientId | None = None   # required for a patient, optional for the admin
    # No minimum here: the sign-up rules are not the login's business. Never stripped.
    password: str = Field(min_length=1, max_length=PASSWORD_MAX_LENGTH)

    @model_validator(mode="after")
    def patient_needs_an_id(self) -> "LoginRequest":
        if self.role == "patient" and self.patient_id is None:
            raise ValueError("patient_id is required for a patient")
        return self


class SwitchRequest(BaseModel):
    patient_id: PatientId


class LoginResponse(BaseModel):
    token: str          # send it back in the X-MAP-Session header
    expires_at: datetime
    role: str
    patient_id: str
    label: str


@router.get("/patients", response_model=list[PatientOption])
def list_patients(_: sessions.Session = Depends(require_admin)) -> list[PatientOption]:
    """Every patient on the HAPI server, sorted by label, for the admin's patient picker."""
    try:
        patients = records.list_patients()
    except records.RecordsUnavailableError as error:
        raise RequestFailure(error.error_class, detail=_HAPI_DOWN) from error
    return [PatientOption(patient_id=patient_id, label=label) for patient_id, label in patients]


def _response(token: str, session: sessions.Session, label: str) -> LoginResponse:
    return LoginResponse(token=token, expires_at=session.expires_at, role=session.role,
                         patient_id=session.patient_id, label=label)


def _label_of(patient_id: str, *, refusal: RequestFailure) -> str:
    """The patient's label, or `refusal` when HAPI has no such patient."""
    try:
        # None also for an ID that is not FHIR id syntax, which never reaches HAPI's URLs
        label = records.patient_label(patient_id)
    except records.RecordsUnavailableError as error:
        raise RequestFailure(error.error_class, detail=_HAPI_DOWN) from error
    if label is None:
        raise refusal
    return label


@router.post("/login", response_model=LoginResponse)
def login(request: LoginRequest) -> LoginResponse:
    """A session token for one patient, valid for 8 hours."""
    try:
        if request.role == "admin":
            return _admin_login(request)
        assert request.patient_id is not None   # the request model requires it for a patient
        telemetry.bind_patient(request.patient_id)
        if not passwords.check_patient_password(request.patient_id, request.password):
            raise RequestFailure(ErrorClass.LOGIN_FAILED)
        # An unknown ID gets the same answer as a wrong password
        label = _label_of(request.patient_id, refusal=RequestFailure(ErrorClass.LOGIN_FAILED))
    except DatabaseUnavailableError as error:
        raise RequestFailure(error.error_class) from error
    token, session = sessions.issue("patient", request.patient_id)
    return _response(token, session, label)


def _admin_login(request: LoginRequest) -> LoginResponse:
    if not passwords.check_admin_password(request.password):
        raise RequestFailure(ErrorClass.LOGIN_FAILED, detail="Wrong password.")
    if request.patient_id is not None:
        patient_id = request.patient_id
    else:
        try:
            patients = records.list_patients()
        except records.RecordsUnavailableError as error:
            raise RequestFailure(error.error_class, detail=_HAPI_DOWN) from error
        if not patients:
            raise RequestFailure(ErrorClass.PATIENT_NOT_FOUND, detail="There are no patients yet.")
        patient_id = patients[0][0]
    telemetry.bind_patient(patient_id)
    label = _label_of(patient_id, refusal=RequestFailure(ErrorClass.PATIENT_NOT_FOUND))
    token, session = sessions.issue("admin", patient_id)
    return _response(token, session, label)


@router.post("/switch", response_model=LoginResponse)
def switch(request: SwitchRequest, current: sessions.Session = Depends(require_admin)) -> LoginResponse:
    """The admin's session for another patient. It keeps the current expiry, so switching never
    extends a session."""
    telemetry.bind_patient(request.patient_id)
    label = _label_of(request.patient_id, refusal=RequestFailure(ErrorClass.PATIENT_NOT_FOUND))
    token, session = sessions.issue("admin", request.patient_id, current.expires_at)
    return _response(token, session, label)
