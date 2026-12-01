"""The feature flags at the API: chat, sign-up and the daily question limit.
The flag file is a temporary file, the model a function that counts its calls, HAPI a mock transport."""
import importlib
import json
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from adapters.files.flag_file import LocalFlagFile
from adapters.fhir.hapi_client import HapiFhirClient
from api.v1.me import NO_RECORDS_YET
from application import feature_flags, patients, sessions, wiring
from main import app

map_agent_module = importlib.import_module("agent.map_agent")

SESSION_SECRET = "test-session-secret-of-at-least-32-chars"
ASK = {"messages": [{"role": "user", "content": "What medications am I on?"}]}
SIGN_UP = {"given": "Ada", "family": "Lovelace", "birth_date": "1990-12-10", "gender": "female",
           "password": "a-long-enough-password"}


class Usage:
    def __init__(self) -> None:
        self.limits: list[int] = []
        self.allow = True
        self.error: Exception | None = None

    def try_take_question(self, limit: int) -> bool:
        self.limits.append(limit)
        if self.error:
            raise self.error
        return self.allow


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.path = tmp_path / "flags.json"
        self.model_calls = 0
        self.hapi_requests: list[httpx.Request] = []
        self.usage = Usage()
        self.has_records = True

    def flags(self, **flags: object) -> None:
        self.path.write_text(json.dumps(flags))
        feature_flags.reset()


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    env = Env(tmp_path)

    def model(messages, info) -> ModelResponse:
        env.model_calls += 1
        return ModelResponse(parts=[TextPart("fine")])

    def hapi(request: httpx.Request) -> httpx.Response:
        env.hapi_requests.append(request)
        return httpx.Response(200, json={})

    client = HapiFhirClient("http://hapi.test/fhir", transport=httpx.MockTransport(hapi))
    monkeypatch.setenv("SESSION_SECRET", SESSION_SECRET)
    monkeypatch.setattr(wiring, "api_flag_file", lambda: LocalFlagFile(env.path))
    monkeypatch.setattr(wiring, "api_usage_store", lambda: env.usage)
    monkeypatch.setattr(wiring, "api_hapi_client", lambda: client)
    monkeypatch.setattr(patients, "index_patient", lambda patient: True)
    monkeypatch.setattr(patients, "has_records", lambda patient_id: env.has_records)
    monkeypatch.setattr(map_agent_module.map_agent, "model", FunctionModel(model))
    return env


def ask() -> httpx.Response:
    token, _ = sessions.issue("patient", "p-1")
    return TestClient(app).post("/api/v1/me/ask", json=ASK, headers={"X-MAP-Session": token})


def test_chat_off_answers_503_without_calling_the_model(env: Env) -> None:
    env.flags(chat=False)

    response = ask()

    assert response.status_code == 503
    body = response.json()
    assert body["error_class"] == "feature_paused" and body["detail"] == "Chat is paused. Try again later."
    assert "trace_id" in body
    assert env.model_calls == 0 and env.usage.limits == []


def test_signup_off_answers_503_and_nothing_reaches_hapi(env: Env) -> None:
    env.flags(signup=False)

    response = TestClient(app).post("/api/v1/patients", json=SIGN_UP)

    assert response.status_code == 503
    body = response.json()
    assert body["error_class"] == "feature_paused"
    assert body["detail"] == "Sign-up is closed right now. Try again later."
    assert "trace_id" in body
    assert env.hapi_requests == []


def test_a_reached_daily_limit_answers_429_without_calling_the_model(env: Env) -> None:
    env.flags(daily_question_limit=3)
    env.usage.allow = False

    response = ask()

    assert response.status_code == 429
    body = response.json()
    assert body["error_class"] == "daily_limit"
    assert body["detail"] == "Today's question limit is reached. Try again tomorrow."
    assert "trace_id" in body
    assert env.usage.limits == [3] and env.model_calls == 0


def test_a_patient_without_records_does_not_use_up_a_question(env: Env) -> None:
    env.has_records = False
    env.usage.allow = False

    response = ask()

    assert response.status_code == 200 and response.json() == {"response": NO_RECORDS_YET}
    assert env.usage.limits == [] and env.model_calls == 0


def test_with_the_flags_on_a_question_is_counted_and_answered(env: Env) -> None:
    response = ask()

    assert response.status_code == 200 and response.json() == {"response": "fine"}
    assert env.usage.limits == [1000]   # the default, from DAILY_QUESTION_LIMIT
    assert env.model_calls == 1
    assert TestClient(app).post("/api/v1/patients", json=SIGN_UP).status_code == 201


def test_a_database_failure_while_counting_answers_503(env: Env) -> None:
    env.usage.error = psycopg.OperationalError("connection refused")

    response = ask()

    assert response.status_code == 503 and response.json()["error_class"] == "postgres_unavailable"
    assert env.model_calls == 0
