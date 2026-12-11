"""The chat (1 route). Read-only, and the only test that calls the language model: once.

With the stub model (CI) the answer cites the first record the search returned; with the real
model it cites what it chose. Either way every citation must be one of the patient's own records.
"""
import re

import httpx
import pytest

CITATION = re.compile(r"\b([A-Z][A-Za-z]{1,63})/([A-Za-z0-9.\-]{1,64})")


@pytest.mark.public
def test_the_answer_cites_the_patients_own_records(client: httpx.Client, patient: dict, record_ids) -> None:
    response = client.post("/api/v1/me/ask", headers=patient, timeout=300,
                           json={"messages": [{"role": "user", "content": "Which conditions are in my record?"}]})
    if response.status_code in (502, 503) and response.json().get("error_class") in ("model_error", "model_quota"):
        pytest.skip("the language model was unavailable")
    assert response.status_code == 200, response.text

    answer = response.json()["response"]
    cited = {f"{kind}/{fhir_id}" for kind, fhir_id in CITATION.findall(answer)}
    assert cited, f"the answer cites no record: {answer}"
    types = client.get("/api/v1/me/records", headers=patient).json()["types"]
    own = set().union(*(record_ids(patient, kind) for kind in {c.split("/")[0] for c in cited}
                        if kind in types))
    assert cited <= own, f"cited records that are not the patient's: {cited - own}"


@pytest.mark.public
def test_the_patient_cannot_name_another_patient(client: httpx.Client, patient: dict) -> None:
    response = client.post("/api/v1/me/ask", headers=patient, json={
        "patient_id": "someone-else", "messages": [{"role": "user", "content": "Hello"}]})

    assert response.status_code == 422   # refused before the model is called
