"""application/records.py over a HAPI that is an httpx.MockTransport: no server, no network."""
from collections.abc import Callable

import httpx
import pytest

from adapters.fhir.hapi_client import HapiFhirClient
from application import records, wiring
from domains.retrieval.errors import ConfigurationError

BASE = "http://hapi:8080/fhir"
ANN = "aaaaaaaa-1111-2222-3333-444444444444"
BEN = "bbbbbbbb-1111-2222-3333-444444444444"

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def hapi(monkeypatch: pytest.MonkeyPatch) -> Callable[[Handler], list[httpx.Request]]:
    """Make records.py talk to `handler` instead of HAPI; returns the requests it receives."""
    def install(handler: Handler) -> list[httpx.Request]:
        received: list[httpx.Request] = []

        def record(request: httpx.Request) -> httpx.Response:
            received.append(request)
            return handler(request)

        client = HapiFhirClient(BASE, transport=httpx.MockTransport(record))
        monkeypatch.setattr(wiring, "api_hapi_client", lambda: client)
        return received
    return install


def patient(patient_id: str, given: str, family: str, **extra) -> dict:
    # Synthea appends digits to names; the label drops them
    return {"resourceType": "Patient", "id": patient_id, "gender": "female", "birthDate": "1990-01-01",
            "name": [{"given": [f"{given}12"], "family": f"{family}34"}], **extra}


def searchset(*resources: dict, next_url: str | None = None) -> dict:
    links = [{"relation": "self", "url": f"{BASE}/whatever"}]
    if next_url:
        links.append({"relation": "next", "url": next_url})
    return {"resourceType": "Bundle", "type": "searchset", "link": links,
            "entry": [{"resource": r, "search": {"mode": "match"}} for r in resources]}


def ok(body: dict) -> httpx.Response:
    return httpx.Response(200, json=body)


# ---------- list_patients ----------

def test_list_patients_follows_next_links_and_sorts_by_label(hapi) -> None:
    # HAPI writes the next link with the host it believes it has: the client keeps only its query
    next_url = "http://localhost:8080/fhir?_getpages=abc&_getpagesoffset=1"
    pages = {"Patient": searchset(patient(BEN, "Ben", "Doe"), next_url=next_url),
             "_getpages=abc": searchset(patient(ANN, "Ann", "Doe", deceasedDateTime="2020-02-03T04:05:06Z"))}
    received = hapi(lambda req: ok(pages["_getpages=abc" if "_getpages" in str(req.url) else "Patient"]))

    assert records.list_patients() == [
        (ANN, "Ann Doe, gender female, born 1990-01-01, died 2020-02-03"),
        (BEN, "Ben Doe, gender female, born 1990-01-01"),
    ]
    first, second = received
    assert first.url.path == "/fhir/Patient"
    assert first.url.params["_elements"] == "name,gender,birthDate,deceasedDateTime"
    assert int(first.url.params["_count"]) > 0
    assert str(second.url) == f"{BASE}?_getpages=abc&_getpagesoffset=1"
    # Not HAPI's cached result of the same search: a patient who just signed up must be listed
    assert first.headers["Cache-Control"] == "no-cache"


def test_list_patients_skips_entries_that_are_not_patients(hapi) -> None:
    outcome = {"resourceType": "OperationOutcome", "issue": [{"severity": "warning"}]}
    hapi(lambda req: ok(searchset(patient(ANN, "Ann", "Doe"), outcome)))

    assert [pid for pid, _ in records.list_patients()] == [ANN]


# ---------- patient_label ----------

def test_patient_label_reads_the_patient(hapi) -> None:
    received = hapi(lambda req: ok(patient(ANN, "Ann", "Doe")))

    assert records.patient_label(ANN) == "Ann Doe, gender female, born 1990-01-01"
    assert received[0].url.path == f"/fhir/Patient/{ANN}"


@pytest.mark.parametrize("status", [404, 410])
def test_patient_label_is_none_for_a_missing_or_deleted_patient(hapi, status: int) -> None:
    hapi(lambda req: httpx.Response(status, json={"resourceType": "OperationOutcome"}))

    assert records.patient_label(ANN) is None


@pytest.mark.parametrize("bad_id", ["", "x/_history", "../Observation", "a" * 65])
def test_patient_label_is_none_for_a_malformed_id_without_asking_hapi(hapi, bad_id: str) -> None:
    received = hapi(lambda req: ok(searchset()))

    assert records.patient_label(bad_id) is None
    assert received == []


# ---------- record_page ----------

def test_record_page_sends_sort_count_and_offset(hapi) -> None:
    received = hapi(lambda req: ok(searchset()))

    records.record_page(ANN, "Condition", offset=100)

    request, = received
    assert request.url.path == "/fhir/Condition"
    assert dict(request.url.params) == {"patient": ANN, "_sort": "-onset-date,_id",
                                        "_count": "50", "_offset": "100"}


def test_record_page_renders_one_line_per_record(hapi) -> None:
    lab = {"resourceType": "Observation", "id": "obs-1", "effectiveDateTime": "2020-05-01T10:00:00Z",
           "category": [{"coding": [{"display": "laboratory"}]}],
           "code": {"coding": [{"display": "Hemoglobin A1c"}]}, "valueQuantity": {"value": 5.6, "unit": "%"}}
    undated = {"resourceType": "Observation", "id": "obs-2", "code": {"text": "Smoking status"},
               "valueCodeableConcept": {"text": "Never smoked"}}
    hapi(lambda req: ok(searchset(lab, undated)))

    first, second = records.record_page(ANN, "Observation")
    assert first == records.RecordLine(id="Observation/obs-1", date="2020-05-01",
                                       text="laboratory on 2020-05-01: Hemoglobin A1c = 5.6 %")
    assert (second.id, second.date) == ("Observation/obs-2", None)


def test_every_browsable_type_has_a_descending_sort() -> None:
    assert set(records.BROWSABLE_TYPES) == {
        "Condition", "Observation", "Encounter", "MedicationRequest", "Procedure", "Immunization",
        "AllergyIntolerance", "CarePlan", "ImagingStudy", "DiagnosticReport", "DocumentReference"}
    assert all(sort.startswith("-") for sort in records.BROWSABLE_TYPES.values())


@pytest.mark.parametrize("resource_type, offset", [("Patient", 0), ("Claim", 0), ("observation", 0),
                                                   ("Observation", -1)])
def test_record_page_rejects_an_unknown_type_or_negative_offset(hapi, resource_type: str,
                                                                offset: int) -> None:
    received = hapi(lambda req: ok(searchset()))

    with pytest.raises(ValueError):
        records.record_page(ANN, resource_type, offset)
    assert received == []


# ---------- HAPI failures ----------

CALLS = {
    "list_patients": lambda: records.list_patients(),
    "patient_label": lambda: records.patient_label(ANN),
    "record_page": lambda: records.record_page(ANN, "Observation"),
}


def refuse_connection(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


def timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("timed out", request=request)


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS.keys())
@pytest.mark.parametrize("handler", [
    refuse_connection,
    timeout,
    lambda req: httpx.Response(500, json={"resourceType": "OperationOutcome",
                                          "issue": [{"diagnostics": "HAPI-0000: boom"}]}),
    lambda req: httpx.Response(400, text="bad request"),
    lambda req: httpx.Response(200, text="<html>proxy error</html>"),
], ids=["refused", "timeout", "500", "400", "html"])
def test_hapi_failures_raise_records_unavailable(hapi, call, handler) -> None:
    hapi(handler)

    with pytest.raises(records.RecordsUnavailableError):
        call()


def test_a_failing_next_page_raises_records_unavailable(hapi) -> None:
    first = searchset(patient(ANN, "Ann", "Doe"), next_url=f"{BASE}?_getpages=abc")
    hapi(lambda req: httpx.Response(500) if "_getpages" in str(req.url) else ok(first))

    with pytest.raises(records.RecordsUnavailableError):
        records.list_patients()


# ---------- wiring ----------

def test_api_hapi_client_is_built_once_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    wiring.api_hapi_client.cache_clear()
    monkeypatch.setenv("FHIR_SERVER_URL", "http://hapi:8080/fhir/")
    try:
        client = wiring.api_hapi_client()
        assert client.base_url == "http://hapi:8080/fhir"
        assert wiring.api_hapi_client() is client
    finally:
        wiring.api_hapi_client.cache_clear()


def test_api_hapi_client_needs_the_server_url(monkeypatch: pytest.MonkeyPatch) -> None:
    wiring.api_hapi_client.cache_clear()
    monkeypatch.delenv("FHIR_SERVER_URL", raising=False)
    try:
        with pytest.raises(ConfigurationError, match="FHIR_SERVER_URL"):
            wiring.api_hapi_client()
    finally:
        wiring.api_hapi_client.cache_clear()
