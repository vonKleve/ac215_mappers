"""Session tokens: a token this server issued reads back; anything else is refused."""
import base64
import json
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from application import sessions
from application.sessions import InvalidSessionError

SECRET = "test-session-secret-of-at-least-32-chars"
OTHER_SECRET = "another-secret-also-at-least-32-characters"


@pytest.fixture(autouse=True)
def session_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SESSION_SECRET", SECRET)


def claims(**changes: object) -> dict[str, object]:
    """Valid claims for patient-a, with `changes` applied (None removes a claim)."""
    now = datetime.now(UTC)
    values = {"sub": "patient-a", "role": "patient", "iat": now, "exp": now + timedelta(hours=1)}
    values.update(changes)
    return {name: value for name, value in values.items() if value is not None}


def test_an_issued_token_reads_back_as_the_same_session() -> None:
    before = datetime.now(UTC)
    token, session = sessions.issue("admin", "patient-a")

    assert sessions.read(token) == session
    assert (session.role, session.patient_id) == ("admin", "patient-a")
    expected = before + timedelta(hours=sessions.SESSION_HOURS)
    assert expected - timedelta(seconds=2) <= session.expires_at <= expected + timedelta(seconds=2)


def test_issue_can_keep_an_expiry() -> None:
    expires_at = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=1)
    token, session = sessions.issue("admin", "patient-b", expires_at)

    assert session.expires_at == expires_at
    assert sessions.read(token) == session


def test_issue_refuses_an_unknown_role() -> None:
    with pytest.raises(ValueError):
        sessions.issue("doctor", "patient-a")


def test_an_expired_token_is_refused() -> None:
    issued = datetime.now(UTC) - timedelta(hours=9)
    token = jwt.encode(claims(iat=issued, exp=issued + timedelta(hours=8)), SECRET, algorithm="HS256")

    with pytest.raises(InvalidSessionError):
        sessions.read(token)


def test_a_token_signed_with_another_key_is_refused() -> None:
    token = jwt.encode(claims(), OTHER_SECRET, algorithm="HS256")

    with pytest.raises(InvalidSessionError):
        sessions.read(token)


def test_the_key_is_read_at_each_call(monkeypatch: pytest.MonkeyPatch) -> None:
    # Rotating SESSION_SECRET signs everyone out
    token, _ = sessions.issue("patient", "patient-a")
    monkeypatch.setenv("SESSION_SECRET", OTHER_SECRET)

    with pytest.raises(InvalidSessionError):
        sessions.read(token)


def test_an_unsigned_alg_none_token_is_refused() -> None:
    def segment(part: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()

    now = int(datetime.now(UTC).timestamp())
    body = {"sub": "patient-a", "role": "admin", "iat": now, "exp": now + 3600}
    token = f"{segment({'alg': 'none', 'typ': 'JWT'})}.{segment(body)}."

    with pytest.raises(InvalidSessionError):
        sessions.read(token)


@pytest.mark.parametrize("missing", ["sub", "role", "iat", "exp"])
def test_a_token_without_a_required_claim_is_refused(missing: str) -> None:
    token = jwt.encode(claims(**{missing: None}), SECRET, algorithm="HS256")

    with pytest.raises(InvalidSessionError):
        sessions.read(token)


@pytest.mark.parametrize("changes", [{"role": "doctor"}, {"sub": ""}])
def test_a_signed_token_with_an_unknown_role_or_no_patient_is_refused(changes: dict[str, object]) -> None:
    token = jwt.encode(claims(**changes), SECRET, algorithm="HS256")

    with pytest.raises(InvalidSessionError):
        sessions.read(token)


@pytest.mark.parametrize("token", ["", "not-a-token", "a.b.c"])
def test_garbage_is_refused(token: str) -> None:
    with pytest.raises(InvalidSessionError):
        sessions.read(token)
