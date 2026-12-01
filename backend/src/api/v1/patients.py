"""Sign-up: create a patient. No session needed; the new patient then logs in with its ID and password.

Invalid input is refused with 422 before anything reaches HAPI. The response carries the new ID
once; the sign-up screen shows it to the visitor and logs them in with it and the password.
The password is stored as a hash and never returned.
"""
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, status
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from api.dependencies import require_signup_enabled
from api.observability import RequestFailure
from application import patients, records
from application.settings import PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH
from domains.retrieval.errors import DatabaseUnavailableError

router = APIRouter(prefix="/patients", tags=["Patients"])

# Surrounding spaces are dropped first, so "  " counts as empty
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


def _not_in_future(value: date) -> date:
    if value > date.today():
        raise ValueError("must not be in the future")
    return value


class CreatePatientRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    given: Name
    family: Name
    birth_date: Annotated[date, AfterValidator(_not_in_future)]
    gender: Literal["male", "female", "other", "unknown"]
    # Never stripped: spaces count, as in any password
    password: str = Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)


class CreatePatientResponse(BaseModel):
    patient_id: str   # log in with it; shown to the visitor once
    label: str


@router.post("", response_model=CreatePatientResponse, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(require_signup_enabled)])
def create_patient(request: CreatePatientRequest) -> CreatePatientResponse:
    """Create a patient with an empty record. Returns its new ID (a random UUID) and label."""
    try:
        patient_id, label = patients.create_patient(request.given, request.family,
                                                    request.birth_date, request.gender, request.password)
    except (DatabaseUnavailableError, records.RecordsUnavailableError, patients.PatientRejectedError) as error:
        raise RequestFailure(error.error_class) from error
    return CreatePatientResponse(patient_id=patient_id, label=label)
