"""Spans of every test go to memory. The provider is installed here, before any test imports
main.py, and application/telemetry.py keeps a provider it finds instead of replacing it."""
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

SPANS = InMemorySpanExporter()
_provider = TracerProvider()
_provider.add_span_processor(SimpleSpanProcessor(SPANS))
trace.set_tracer_provider(_provider)


@pytest.fixture
def spans() -> InMemorySpanExporter:
    """The spans finished during this test."""
    SPANS.clear()
    return SPANS


class _UnlimitedUsage:
    def try_take_question(self, limit: int) -> bool:
        return True


@pytest.fixture(autouse=True)
def feature_flags_off(monkeypatch: pytest.MonkeyPatch):
    """No flag file, a high daily limit and no database: tests that need otherwise set their own."""
    from application import feature_flags, wiring

    monkeypatch.delenv("FEATURE_FLAGS", raising=False)
    monkeypatch.setenv("DAILY_QUESTION_LIMIT", "1000")
    monkeypatch.setattr(wiring, "api_flag_file", lambda: None)
    monkeypatch.setattr(wiring, "api_usage_store", lambda: _UnlimitedUsage())
    feature_flags.reset()
    yield
    feature_flags.reset()
