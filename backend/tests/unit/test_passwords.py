"""application/passwords.py: the admin password, the demo fallback, and the patients' own hashes.
The table is the in-memory fake of conftest.py."""
import psycopg
import pytest

from application import passwords
from conftest import ADMIN_PASSWORD, DEMO_PASSWORD, FakePasswordsStore
from domains.retrieval.errors import DatabaseUnavailableError

OWN = "my-own-long-password"


def test_the_length_range_is_the_nist_one() -> None:
    assert (passwords.PASSWORD_MIN_LENGTH, passwords.PASSWORD_MAX_LENGTH) == (15, 128)


def test_a_hash_is_argon2id_and_salted() -> None:
    first, second = passwords.hash_password(OWN), passwords.hash_password(OWN)

    assert first.startswith("$argon2id$") and OWN not in first
    assert first != second


def test_the_admin_password_is_checked_against_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    assert passwords.check_admin_password(ADMIN_PASSWORD)
    assert not passwords.check_admin_password(DEMO_PASSWORD)
    assert not passwords.check_admin_password("")
    monkeypatch.setenv("ADMIN_PASSWORD", "changed-admin-password")   # read at call time
    assert passwords.check_admin_password("changed-admin-password")
    assert not passwords.check_admin_password(ADMIN_PASSWORD)


def test_a_non_ascii_password_is_compared_as_utf8(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADMIN_PASSWORD", "pässwörd-ünïcode-123")

    assert passwords.check_admin_password("pässwörd-ünïcode-123")


def test_a_patient_without_a_row_gives_the_demo_password() -> None:
    assert passwords.check_patient_password("synthea-1", DEMO_PASSWORD)
    assert not passwords.check_patient_password("synthea-1", ADMIN_PASSWORD)
    assert not passwords.check_patient_password("synthea-1", "wrong")


def test_a_patient_with_a_row_gives_its_own_password_and_not_the_demo_one(
        passwords_store: FakePasswordsStore) -> None:
    passwords.set_patient_password("new-1", OWN)

    assert passwords.check_patient_password("new-1", OWN)
    assert not passwords.check_patient_password("new-1", DEMO_PASSWORD)
    assert not passwords.check_patient_password("new-1", OWN + " ")   # never stripped
    assert passwords_store.hashes["new-1"] != OWN


def test_a_corrupt_hash_is_a_failed_login(passwords_store: FakePasswordsStore) -> None:
    passwords_store.hashes["new-1"] = "not-a-hash"

    assert not passwords.check_patient_password("new-1", "not-a-hash")
    assert not passwords.check_patient_password("new-1", DEMO_PASSWORD)


@pytest.mark.parametrize("call", [
    lambda: passwords.check_patient_password("p", OWN),
    lambda: passwords.set_patient_password("p", OWN),
])
def test_a_database_failure_is_a_domain_error(passwords_store: FakePasswordsStore,
                                              monkeypatch: pytest.MonkeyPatch, call) -> None:
    def broken(*args: str) -> None:
        raise psycopg.OperationalError("connection refused")
    for method in ("get_hash", "add"):
        monkeypatch.setattr(passwords_store, method, broken)

    with pytest.raises(DatabaseUnavailableError):
        call()
