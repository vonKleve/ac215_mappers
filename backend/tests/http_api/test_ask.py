"""The chat (1 route). Read-only, and the only test that calls the language model: once.

With the stub model (CI) the answer cites the first record the search returned; with the real
model it cites what it chose, and two answers to the same question differ.

A citation is what the chat links: "Type/id" inside square brackets, alone or in a list such as
[Condition/1, Observation/2] (frontend/src/features/chat/ChatPanel.tsx). Other text with a slash,
such as "Obesity/Severely obese", is prose. The answer must cite at least one of the patient's own
records. A cited ID that isn't one of them is reported as a warning, not a failure: the real model
now and then garbles an ID (the evaluation's citation validity is 0.96), and such an ID names no
record at all. The login decides whose records the agent can read, so it can't cite another
patient's; test_the_patient_cannot_name_another_patient and the API tests cover that scoping.
"""
import re
import warnings

import httpx
import pytest

CITATION = re.compile(r"[A-Z][A-Za-z]{1,63}/[A-Za-z0-9.\-]{1,64}")
BRACKETS = re.compile(r"\[([^\[\]]+)\]")


def citations(answer: str) -> set[str]:
    """Every "Type/id" the chat would link: the bracketed ones, as ChatPanel finds them."""
    return {item for group in BRACKETS.findall(answer)
            for item in re.split(r"\s*[,;]\s*", group.strip()) if CITATION.fullmatch(item)}


@pytest.mark.public
def test_the_answer_cites_the_patients_own_records(client: httpx.Client, patient: dict, record_ids) -> None:
    response = client.post("/api/v1/me/ask", headers=patient, timeout=300,
                           json={"messages": [{"role": "user", "content": "Which conditions are in my record?"}]})
    if response.status_code in (502, 503) and response.json().get("error_class") in ("model_error", "model_quota"):
        pytest.skip("the language model was unavailable")
    assert response.status_code == 200, response.text

    answer = response.json()["response"]
    cited = citations(answer)
    assert cited, f"the answer cites no record: {answer}"
    types = client.get("/api/v1/me/records", headers=patient).json()["types"]
    own = set().union(*(record_ids(patient, kind) for kind in {c.split("/")[0] for c in cited}
                        if kind in types))
    assert cited & own, f"the answer cites none of the patient's records: {sorted(cited)}"
    if unknown := cited - own:
        warnings.warn(f"cited IDs that name none of the patient's records: {sorted(unknown)}", stacklevel=1)


def test_citations_are_the_bracketed_ids_the_chat_links() -> None:
    answer = ("Your record lists Obesity/Severely obese [Condition/a-1]. Your readings "
              "[Observation/b.2, Observation/c-3; MedicationRequest/d] and [a note] and [Observation/].")

    assert citations(answer) == {"Condition/a-1", "Observation/b.2", "Observation/c-3", "MedicationRequest/d"}


@pytest.mark.public
def test_the_patient_cannot_name_another_patient(client: httpx.Client, patient: dict) -> None:
    response = client.post("/api/v1/me/ask", headers=patient, json={
        "patient_id": "someone-else", "messages": [{"role": "user", "content": "Hello"}]})

    assert response.status_code == 422   # refused before the model is called
