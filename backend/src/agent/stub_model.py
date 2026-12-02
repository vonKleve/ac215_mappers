"""A deterministic stand-in for the language model, for CI and local system tests.

LANGUAGE_MODEL=test selects it. It needs no key and no network, and it is never a default.
It makes the same two steps for every question, so a test can check the whole chat path
(API, record search, citations) without a real model:

1. On the first model request it calls search_patient_records with the user's question.
2. On the next one it answers with one sentence that cites the first record the tool returned,
   in MAP's citation format [ResourceType/id].
"""
import logging
import re

from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

logger = logging.getLogger(__name__)

STUB_LANGUAGE_MODEL = "test"
SEARCH_TOOL = "search_patient_records"
_CITATION = re.compile(r"\b([A-Z][A-Za-z]{1,63}/[A-Za-z0-9.\-]{1,64})")


def _question(messages: list[ModelMessage]) -> str:
    """The text of the latest user prompt."""
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            for part in reversed(message.parts):
                if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                    return part.content
    return ""


def _search_result(messages: list[ModelMessage]) -> str | None:
    """What the record search returned during this run, or None if it was not called yet."""
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, ToolReturnPart) and part.tool_name == SEARCH_TOOL:
                    return str(part.content)
    return None


def _respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    result = _search_result(messages)
    if result is None:
        return ModelResponse(parts=[ToolCallPart(SEARCH_TOOL, {"question": _question(messages)})])
    match = _CITATION.search(result)
    if match is None:
        return ModelResponse(parts=[TextPart("I found no matching records.")])
    return ModelResponse(parts=[TextPart(f"The record search found this: [{match.group(1)}].")])


def stub_model() -> FunctionModel:
    return FunctionModel(_respond, model_name=STUB_LANGUAGE_MODEL)


def warn_if_stub(language_model: str | None) -> None:
    """A warning at start-up, so nobody mistakes the stub for the real model."""
    if language_model == STUB_LANGUAGE_MODEL:
        logger.warning("LANGUAGE_MODEL=test: answers come from a fixed stub, not a language model. "
                       "Use it for tests only.")
