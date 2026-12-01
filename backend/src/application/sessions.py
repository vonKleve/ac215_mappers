"""Session tokens: who is signed in, as which role, until when.

A token is a JWT signed with HS256 under SESSION_SECRET. Its claims are `sub` (the patient ID),
`role` ("patient" or "admin"), `iat` and `exp`. The API takes the patient from the token on
every request, never from the request body, so a client cannot switch patients by editing a field.

The only module that imports jwt. The key is read at each call, not at import, so tests and
the start-up check (application/settings.py) see the current environment.
"""
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt

SESSION_HOURS = 8
ROLES = ("patient", "admin")
_ALGORITHM = "HS256"
_REQUIRED_CLAIMS = ["exp", "iat", "sub", "role"]


@dataclass(frozen=True)
class Session:
    role: str             # "patient" or "admin"; both are bound to one patient
    patient_id: str
    expires_at: datetime  # UTC


class InvalidSessionError(Exception):
    """The token is malformed, forged, expired, or lacks a claim."""


def issue(role: str, patient_id: str, expires_at: datetime | None = None) -> tuple[str, Session]:
    """A new token for this patient, valid for SESSION_HOURS, and the session it encodes.
    `expires_at` keeps an existing session's expiry (an admin switching patient), so it never extends."""
    if role not in ROLES:
        raise ValueError(f"Unknown role {role!r}.")
    # JWT times are whole seconds, so drop the microseconds: the Session then matches what read() returns
    issued_at = datetime.now(UTC).replace(microsecond=0)
    expires_at = expires_at or issued_at + timedelta(hours=SESSION_HOURS)
    claims = {"sub": patient_id, "role": role, "iat": issued_at, "exp": expires_at}
    token = jwt.encode(claims, _key(), algorithm=_ALGORITHM)
    return token, Session(role=role, patient_id=patient_id, expires_at=expires_at)


def read(token: str) -> Session:
    """The session in a token this server issued. Raises InvalidSessionError for any other token."""
    try:
        # A fixed algorithm list, so a token that says `alg: none` (or any other alg) is refused
        claims = jwt.decode(token, _key(), algorithms=[_ALGORITHM],
                            options={"require": _REQUIRED_CLAIMS})
    except jwt.InvalidTokenError as error:
        raise InvalidSessionError(str(error)) from error
    role, patient_id = claims["role"], claims["sub"]
    if role not in ROLES or not isinstance(patient_id, str) or not patient_id:
        raise InvalidSessionError("The token has an unknown role or no patient.")
    return Session(role=role, patient_id=patient_id, expires_at=datetime.fromtimestamp(claims["exp"], UTC))


def _key() -> str:
    return os.environ["SESSION_SECRET"]
