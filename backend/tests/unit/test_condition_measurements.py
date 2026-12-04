"""The condition measurements tool: the tests usually used to track a condition, with this
patient's readings. HAPI is an httpx.MockTransport, so every search the tool makes is checked."""
import asyncio
import importlib
from types import SimpleNamespace

import httpx
import pytest
from pydantic_ai.models.test import TestModel

from agent import condition_measurements as cm
from agent.map_agent import PatientContext, find_condition_measurements, map_agent

map_agent_module = importlib.import_module("agent.map_agent")

HAPI_URL = "http://hapi.test/fhir"
PATIENT = "patient-a"
DIABETES, PHARYNGITIS, GINGIVITIS = "44054006", "195662009", "31642005"   # chronic, acute, no tests
A1C, GLUCOSE, TEMPERATURE = "4548-4", "2339-0", "8310-5"


def condition(cid: str, code: str, name: str, onset: str, encounter: str, status: str = "active") -> dict:
    return {"resourceType": "Condition", "id": cid,
            "code": {"coding": [{"system": "http://snomed.info/sct", "code": code, "display": name}]},
            "clinicalStatus": {"coding": [{"code": status}]}, "onsetDateTime": onset,
            "encounter": {"reference": f"Encounter/{encounter}"}, "subject": {"reference": f"Patient/{PATIENT}"}}


def observation(oid: str, loinc: str, name: str, date: str, value: float, unit: str, encounter: str) -> dict:
    return {"resourceType": "Observation", "id": oid, "category": [{"coding": [{"display": "laboratory"}]}],
            "code": {"coding": [{"system": "http://loinc.org", "code": loinc, "display": name}]},
            "effectiveDateTime": date, "valueQuantity": {"value": value, "unit": unit},
            "encounter": {"reference": f"Encounter/{encounter}"}}


CONDITIONS = [
    condition("cond-dm", DIABETES, "Diabetes mellitus type 2 (disorder)", "2015-03-02", "enc-dm"),
    condition("cond-throat-1", PHARYNGITIS, "Acute viral pharyngitis (disorder)", "2019-01-10", "enc-throat-1",
              "resolved"),
    condition("cond-throat-2", PHARYNGITIS, "Acute viral pharyngitis (disorder)", "2023-02-01", "enc-throat-2",
              "resolved"),
    condition("cond-gum", GINGIVITIS, "Acute gingivitis (disorder)", "2020-06-01", "enc-dentist"),
]
# Newest first, as HAPI returns them for _sort=-date
OBSERVATIONS = {
    A1C: [observation("obs-a1c-2", A1C, "Hemoglobin A1c", "2025-05-27", 6.4, "%", "enc-wellness"),
          observation("obs-a1c-1", A1C, "Hemoglobin A1c", "2024-05-20", 6.2, "%", "enc-wellness")],
    TEMPERATURE: [observation("obs-temp-other", TEMPERATURE, "Body temperature", "2024-08-01", 37.0, "Cel",
                              "enc-wellness"),
                  observation("obs-temp-throat", TEMPERATURE, "Body temperature", "2023-02-01", 38.4, "Cel",
                              "enc-throat-2")],
}
# The visit whose reason is the pharyngitis (besides the visits where it was diagnosed)
FOLLOW_UP = {"resourceType": "Encounter", "id": "enc-throat-follow-up"}


class FakeHapi:
    """HAPI's search API for the three resource types the tool reads. Keeps every request."""

    def __init__(self, conditions: list[dict] = CONDITIONS) -> None:
        self.conditions = conditions
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        resource_type = request.url.path.rsplit("/", 1)[-1]
        params = request.url.params
        links = []
        if resource_type == "Condition":
            found = self.conditions
        elif resource_type == "Encounter":
            found = [FOLLOW_UP] if params["reason-code"] == PHARYNGITIS else []
        else:
            loinc = params["code"].split("|", 1)[1]
            found = OBSERVATIONS.get(loinc, [])
            if "encounter" in params:
                visits = {v.split("/", 1)[1] for v in params["encounter"].split(",")}
                found = [o for o in found if o["encounter"]["reference"].split("/", 1)[1] in visits]
            if loinc == A1C:   # more A1c readings than one page
                links = [{"relation": "next", "url": f"{HAPI_URL}?_getpages=x"}]
        return httpx.Response(200, json={"resourceType": "Bundle", "type": "searchset", "link": links,
                                         "entry": [{"resource": r} for r in found]})

    def searches(self, resource_type: str) -> list[httpx.QueryParams]:
        return [r.url.params for r in self.requests if r.url.path.endswith(f"/{resource_type}")]


@pytest.fixture
def hapi(monkeypatch: pytest.MonkeyPatch) -> FakeHapi:
    fake = FakeHapi()
    transport = httpx.MockTransport(fake)

    class MockedAsyncClient(httpx.AsyncClient):
        def __init__(self, **kwargs: object) -> None:
            super().__init__(transport=transport, **kwargs)

    monkeypatch.setattr(cm.httpx, "AsyncClient", MockedAsyncClient)
    monkeypatch.setenv("FHIR_SERVER_URL", HAPI_URL)
    return fake


def ask(condition_words: str) -> str:
    ctx = SimpleNamespace(deps=PatientContext(PATIENT, search_records=lambda question, top_k: None))
    return asyncio.run(find_condition_measurements(ctx, condition_words))


def test_the_lookup_file_holds_what_its_docs_say() -> None:
    lookup = cm.load_lookup()
    assert len(lookup) == 416
    assert sum(len(entry.measurements) for entry in lookup.values()) == 855
    assert {entry.course for entry in lookup.values()} == {"acute", "chronic"}
    measurements = [m for entry in lookup.values() for m in entry.measurements]
    assert {m.role for m in measurements} == {"monitor", "diagnose", "safety"}
    assert {m.priority for m in measurements} == {1, 2}
    # Main tests first; only the type 2 diabetes rows have a published source
    diabetes = lookup[DIABETES]
    assert [(m.loinc, m.source) for m in diabetes.measurements[:3]] == [
        (A1C, "CMS122"), ("33914-3", "CMS951"), ("14959-1", "CMS951")]
    assert [m.priority for m in diabetes.measurements] == sorted(m.priority for m in diabetes.measurements)
    assert {m.source for m in measurements} == {"llm", "CMS122", "CMS951"}


@pytest.mark.parametrize(("words", "expected"), [
    ("diabetes", True), ("Type 2 diabetes", True), ("Diabetes mellitus type 2 (disorder)", True),
    (DIABETES, True), ("diab", True), ("prediabetes", False), ("type 1 diabetes", False), ("", False),
])
def test_the_models_words_match_the_record_names(words: str, expected: bool) -> None:
    assert cm.matches(words, DIABETES, "Diabetes mellitus type 2 (disorder)") is expected


def test_plural_words_match_singular_names() -> None:
    assert cm.matches("allergies", "x", "Allergy to mould (finding)")


def test_a_chronic_condition_gets_its_newest_readings_from_the_whole_record(hapi: FakeHapi) -> None:
    answer = ask("diabetes")

    assert "Diabetes mellitus type 2 (disorder): active, first noted 2015-03-02 [Condition/cond-dm]" in answer
    assert "Long-term (chronic) condition" in answer
    # Newest first, each reading with the record to cite; the published source is named
    assert answer.index("[Observation/obs-a1c-2]") < answer.index("[Observation/obs-a1c-1]")
    assert "2025-05-27: 6.4 % [Observation/obs-a1c-2]" in answer
    assert "main, tracks the condition (source: CMS122)" in answer
    assert f"older readings exist: query_patient_fhir with code=http://loinc.org|{A1C}" in answer
    # Tests the record has no readings of are named once, at the end
    assert "with no readings here:" in answer and "Glucose [Mass/volume] in Blood" in answer
    [search] = [p for p in hapi.searches("Observation") if p["code"].endswith(A1C)]
    assert search["_sort"] == "-date" and search["_count"] == str(cm.CHRONIC_READINGS)
    assert "encounter" not in search
    assert hapi.searches("Encounter") == []   # a chronic condition doesn't look for its visits


def test_the_result_names_the_codes_of_the_condition_and_its_tests_with_readings(hapi: FakeHapi) -> None:
    result = asyncio.run(cm.find("diabetes", PATIENT, HAPI_URL))
    # for the MedlinePlus pages the tool adds: the condition, and only the tests with readings
    assert result.codes == ((f"http://snomed.info/sct|{DIABETES}", "Diabetes mellitus type 2 (disorder)"),
                            (f"http://loinc.org|{A1C}", "Hemoglobin A1c/Hemoglobin.total in Blood"))


def test_an_acute_condition_gets_only_readings_from_its_own_visits(hapi: FakeHapi) -> None:
    answer = ask("pharyngitis")

    assert "2 episodes" in answer and "[Condition/cond-throat-2, Condition/cond-throat-1]" in answer
    assert "Short-term (acute) condition: only readings taken at its own visits (3 found)" in answer
    assert "[Observation/obs-temp-throat]" in answer
    assert "obs-temp-other" not in answer    # a temperature from a visit for something else
    [visits] = hapi.searches("Encounter")
    assert visits["reason-code"] == PHARYNGITIS
    [search] = hapi.searches("Observation")
    assert set(search["encounter"].split(",")) == {
        "Encounter/enc-throat-1", "Encounter/enc-throat-2", "Encounter/enc-throat-follow-up"}


def test_every_search_is_for_the_bound_patient_only(hapi: FakeHapi) -> None:
    ask("diabetes")
    ask("pharyngitis")
    assert hapi.requests
    for request in hapi.requests:
        assert request.url.params.get_list("patient") == [PATIENT]
        assert request.headers["Cache-Control"] == "no-cache"


def test_a_condition_with_no_tests_listed_says_so(hapi: FakeHapi) -> None:
    answer = ask("gingivitis")
    assert "[Condition/cond-gum]" in answer
    assert "No tests are listed for this condition" in answer
    assert hapi.searches("Observation") == []


def test_no_match_lists_the_conditions_that_have_tests(hapi: FakeHapi) -> None:
    answer = ask("asthma")
    assert answer.startswith("No condition matching 'asthma' in this patient's record.")
    assert "Diabetes mellitus type 2 (disorder)" in answer and "Acute viral pharyngitis (disorder)" in answer
    assert "gingivitis" not in answer    # no tests listed, so no use to the model
    assert hapi.searches("Observation") == []


def test_too_many_matches_ask_the_model_to_pick_one(hapi: FakeHapi) -> None:
    hapi.conditions = [condition(f"c{i}", f"code-{i}", f"Chronic pain of site {i} (finding)", "2020-01-01", "e")
                       for i in range(cm.MAX_MATCHES + 1)]
    answer = ask("chronic pain")
    assert answer.startswith("Several of this patient's conditions match 'chronic pain'")
    assert hapi.searches("Observation") == []


def test_a_condition_the_lookup_doesnt_know_is_reported(hapi: FakeHapi) -> None:
    hapi.conditions = [condition("c-new", "999999", "Uploaded rare condition (disorder)", "2026-01-01", "e")]
    answer = ask("rare condition")
    assert "[Condition/c-new]" in answer and "has no entry for this condition" in answer


@pytest.mark.parametrize(("failure", "expected"), [
    (lambda request: (_ for _ in ()).throw(httpx.ConnectError("refused")), "Could not reach"),
    (lambda request: httpx.Response(500, text="boom"), "error 500"),
    (lambda request: httpx.Response(200, text="not json"), "unreadable"),
])
def test_a_hapi_failure_returns_a_message_instead_of_failing_the_chat(
        monkeypatch: pytest.MonkeyPatch, failure, expected: str) -> None:
    transport = httpx.MockTransport(failure)

    class MockedAsyncClient(httpx.AsyncClient):
        def __init__(self, **kwargs: object) -> None:
            super().__init__(transport=transport, **kwargs)

    monkeypatch.setattr(cm.httpx, "AsyncClient", MockedAsyncClient)
    monkeypatch.setenv("FHIR_SERVER_URL", HAPI_URL)
    answer = ask("diabetes")
    assert expected in answer and "query_patient_fhir" in answer


def test_without_a_fhir_server_the_tool_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FHIR_SERVER_URL", raising=False)
    assert ask("diabetes").startswith("Error: FHIR_SERVER_URL")


@pytest.mark.parametrize(("setting", "offered"), [(None, True), ("on", True), ("off", False), ("OFF", False)])
def test_the_setting_turns_the_tool_and_its_instruction_on_and_off(
        monkeypatch: pytest.MonkeyPatch, setting: str | None, offered: bool) -> None:
    if setting is None:
        monkeypatch.delenv("CONDITION_MEASUREMENTS_TOOL", raising=False)
    else:
        monkeypatch.setenv("CONDITION_MEASUREMENTS_TOOL", setting)
    model = TestModel(call_tools=[])
    deps = PatientContext(PATIENT, search_records=lambda question, top_k: None)
    with map_agent.override(model=model):
        result = map_agent.run_sync("How is my diabetes doing?", deps=deps)

    tools = [tool.name for tool in model.last_model_request_parameters.function_tools]
    assert ("find_condition_measurements" in tools) is offered
    assert {"search_patient_records", "query_patient_fhir"} <= set(tools)
    instructions = result.all_messages()[0].instructions or ""
    assert ("find_condition_measurements" in instructions) is offered
