"""The Records tab and the admin's record search (5 routes). Read-only."""
import httpx
import pytest


@pytest.mark.public
def test_the_record_types_are_listed(client: httpx.Client, patient: dict) -> None:
    response = client.get("/api/v1/me/records", headers=patient)

    assert response.status_code == 200, response.text
    assert "Condition" in response.json()["types"]


@pytest.mark.public
def test_the_patient_sees_their_own_conditions(client: httpx.Client, patient: dict) -> None:
    response = client.get("/api/v1/me/records/Condition", headers=patient)

    assert response.status_code == 200, response.text
    page = response.json()
    assert page["resource_type"] == "Condition" and page["offset"] == 0
    assert page["records"], "the patient with records has no conditions"
    assert all(record["id"].startswith("Condition/") and record["text"] for record in page["records"])


@pytest.mark.public
def test_an_unknown_record_type_is_404(client: httpx.Client, patient: dict) -> None:
    assert client.get("/api/v1/me/records/Claim", headers=patient).status_code == 404


def test_the_admin_search_returns_only_that_patients_chunks(client: httpx.Client, admin: dict, patient: dict,
                                                            patient_id: str, record_ids) -> None:
    response = client.post("/api/v1/rag/search", headers=admin,
                           json={"prompt": "conditions diagnoses", "patient_id": patient_id, "top_k": 10})

    assert response.status_code == 200, response.text
    evidence = response.json()["evidence"]
    assert evidence, "the record search found nothing for the patient with records"
    assert {item["patient_id"] for item in evidence} == {patient_id}
    # Every chunk cites one of the patient's own records, as the Records tab lists them
    conditions = record_ids(patient, "Condition")
    cited_conditions = {item["source_reference"] for item in evidence if item["resource_type"] == "Condition"}
    # A patient's own Patient record is always indexed, so ask for the conditions themselves
    assert cited_conditions, "the search found none of the patient's conditions"
    assert cited_conditions <= conditions


def test_the_admin_query_and_chunks_routes_answer(client: httpx.Client, admin: dict, patient_id: str) -> None:
    query = client.post("/api/v1/rag/query", headers=admin,
                        json={"prompt": "conditions", "patient_id": patient_id, "top_k": 5})
    assert query.status_code == 200, query.text
    assert query.json()["status"] in ("answered", "insufficient_evidence")
    assert {item["patient_id"] for item in query.json()["evidence"]} <= {patient_id}

    record_ids = [item["source_reference"] for item in query.json()["evidence"]][:3]
    if record_ids:
        chunks = client.post("/api/v1/rag/chunks", headers=admin,
                             json={"patient_id": patient_id, "record_ids": record_ids})
        assert chunks.status_code == 200, chunks.text
        assert {chunk["record_id"] for chunk in chunks.json()["chunks"]} <= set(record_ids)


def test_a_patient_cannot_use_the_record_search(client: httpx.Client, patient: dict, patient_id: str) -> None:
    body = {"prompt": "conditions", "patient_id": patient_id}
    for route in ("/api/v1/rag/search", "/api/v1/rag/query"):
        assert client.post(route, headers=patient, json=body).status_code == 403
    chunks = client.post("/api/v1/rag/chunks", headers=patient,
                         json={"patient_id": patient_id, "record_ids": ["Condition/x"]})
    assert chunks.status_code == 403
