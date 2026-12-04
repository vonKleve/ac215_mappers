"""Passwords: the admin's, the demo patients' and the patients' own.

- The admin's password is ADMIN_PASSWORD.
- A patient created through sign-up has its own, stored as an Argon2id hash (patient_passwords).
- Every other patient (the Synthea patients, sign-ups from before passwords) gives
  DEMO_PATIENT_PASSWORD.

The only module that imports argon2. The two environment variables are read at each call, like
SESSION_SECRET, so tests and the start-up check (application/settings.py) see the current
environment. A password is never logged, put on a span or put in an error message.
"""
import hmac
import os

import argon2
import psycopg
from argon2.exceptions import InvalidHashError, VerificationError

from adapters.store.ingestion_adapter import database_error
from application import wiring
from application.settings import PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH

__all__ = ["PASSWORD_MAX_LENGTH", "PASSWORD_MIN_LENGTH", "check_admin_password", "check_patient_password",
           "hash_password", "set_patient_password"]

# Argon2id with OWASP's first setting (Password Storage Cheat Sheet): 19 MiB, 2 passes, 1 lane.
# The library default takes 64 MiB, and up to 40 hashes run at once (FastAPI's thread pool), which
# a burst of sign-ups could turn into 2.5 GiB of a 4 GiB instance. A hash records its own
# parameters, so changing them later still verifies the old hashes. The length range is in
# application/settings.py (NIST SP 800-63B-4 section 3.1.1.2: 15 minimum for a sole factor).
_hasher = argon2.PasswordHasher(time_cost=2, memory_cost=19 * 1024, parallelism=1)


def hash_password(password: str) -> str:
    """The Argon2id hash of a password, as a PHC string with its own salt and parameters."""
    return _hasher.hash(password)


def _same(given: str, expected: str) -> bool:
    return hmac.compare_digest(given.encode(), expected.encode())


def check_admin_password(password: str) -> bool:
    return _same(password, os.environ["ADMIN_PASSWORD"])


def check_patient_password(patient_id: str, password: str) -> bool:
    """A patient with a stored hash must give that password, any other the demo password.
    Raises DatabaseUnavailableError when the hash can't be read."""
    try:
        stored = wiring.api_passwords_store().get_hash(patient_id)
    except psycopg.Error as error:
        raise database_error(error) from error
    if stored is None:
        return _same(password, os.environ["DEMO_PATIENT_PASSWORD"])
    try:
        return _hasher.verify(stored, password)
    except (VerificationError, InvalidHashError):   # wrong password, or a hash that can't be read
        return False


def set_patient_password(patient_id: str, password: str) -> None:
    """Store the patient's own password. Raises DatabaseUnavailableError on a database failure."""
    try:
        wiring.api_passwords_store().add(patient_id, hash_password(password))
    except psycopg.Error as error:
        raise database_error(error) from error

