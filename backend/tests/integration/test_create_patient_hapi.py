"""Sign-up against a real HAPI server. Skipped unless MAP_TEST_HAPI_URL is set, e.g. with Compose up:

    MAP_TEST_HAPI_URL=http://localhost:8080/fhir uv run pytest backend/tests/integration/test_create_patient_hapi.py

It writes one tagged test Patient to that HAPI (and leaves it there). The index is a no-op fake.
"""
import os
import uuid
from datetime import date

import pytest

from adapters.fhir.hapi_client import HapiFhirClient
from application import patients, records, wiring

HAPI_URL = os.environ.get("MAP_TEST_HAPI_URL")
pytestmark = pytest.mark.skipif(not HAPI_URL, reason="set MAP_TEST_HAPI_URL to run against a real HAPI")


@pytest.fixture
def hapi(monkeypatch: pytest.MonkeyPatch) -> HapiFhirClient:
    client = HapiFhirClient(HAPI_URL, timeout_s=30)
    monkeypatch.setattr(wiring, "api_hapi_client", lambda: client)
    monkeypatch.setattr(patients, "index_patient", lambda patient: True)
    return client


def test_hapi_stores_the_sign_up_patient_under_its_uuid_with_the_tag(hapi: HapiFhirClient) -> None:
    patient_id, label = patients.create_patient("Test", "Signup", date(2000, 1, 1), "unknown",
                                                 "a-test-password-1234")

    stored = hapi.read("Patient", patient_id)

    assert uuid.UUID(patient_id)
    assert stored is not None and stored["id"] == patient_id
    assert patients.is_sign_up(stored)
    assert records.patient_label(patient_id) == label
    assert patient_id in [pid for pid, _ in records.list_patients()]   # the admin's list
    assert patients.has_records(patient_id) is False
