"""The signed-in patient's own records and chat.

Every route takes the patient from the session token (X-MAP-Session), never from the request,
so a client cannot read or ask about another patient by changing a field.
"""
from collections.abc import Callable
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from opentelemetry import trace
from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import (Agent, ModelMessage, ModelRequest, ModelResponse, TextPart, ToolCallPart,
                         ToolReturnPart, UserPromptPart)

from agent.map_agent import USAGE_LIMITS, PatientContext, failure_class
from api.dependencies import get_conversational_agent, get_record_retriever, get_session
from api.observability import RequestFailure
from application import records, telemetry
from application.sessions import Session
from domains.retrieval.models import RetrievalResult

router = APIRouter(prefix="/me", tags=["Me"])


class RecordTypes(BaseModel):
    types: list[str]


class RecordItem(BaseModel):
    id: str            # "Observation/123", as the chat cites it
    date: str | None   # YYYY-MM-DD
    text: str


class RecordPage(BaseModel):
    resource_type: str
    offset: int
    records: list[RecordItem]
    next_offset: int | None   # None on the last page


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class AskRequest(BaseModel):
    # A patient_id here is refused (422): the patient comes from the token
    model_config = ConfigDict(extra="forbid")

    messages: list[ChatMessage] = Field(min_length=1)


# One tool call the agent made while answering, and what the tool returned to it
class ToolCall(BaseModel):
    tool: str
    args: dict
    output: str


class AskResponse(BaseModel):
    response: str
    # Admin sessions only, for evaluation: the tool calls the answer was written from
    tool_calls: list[ToolCall] | None = None


# The tool calls of one agent run, each paired with its result by tool_call_id, in call order
def tool_calls(messages: list[ModelMessage]) -> list[ToolCall]:
    calls = {part.tool_call_id: part for message in messages for part in message.parts
             if isinstance(part, ToolCallPart)}
    return [ToolCall(tool=part.tool_name, args=calls[part.tool_call_id].args_as_dict(),
                     output=part.model_response_str())
            for message in messages for part in message.parts
            if isinstance(part, ToolReturnPart) and part.tool_call_id in calls]


@router.get("/records", response_model=RecordTypes, dependencies=[Depends(get_session)])
def record_types() -> RecordTypes:
    """The record types one can browse, in display order. The same for every patient."""
    return RecordTypes(types=list(records.BROWSABLE_TYPES))


@router.get("/records/{resource_type}", response_model=RecordPage)
def record_page(
    resource_type: str,
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
) -> RecordPage:
    """One page of the patient's records of one type, newest first."""
    if resource_type not in records.BROWSABLE_TYPES:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such record type.")
    telemetry.bind_patient(session.patient_id)
    try:
        lines = records.record_page(session.patient_id, resource_type, offset)
    except records.RecordsUnavailableError as error:
        raise RequestFailure(error.error_class) from error
    # A full page may be followed by more; a short one is the last
    next_offset = offset + records.PAGE_SIZE if len(lines) >= records.PAGE_SIZE else None
    return RecordPage(
        resource_type=resource_type, offset=offset, next_offset=next_offset,
        records=[RecordItem(id=line.id, date=line.date, text=line.text) for line in lines],
    )


# exclude_none: a patient's response has no tool_calls field at all
@router.post("/ask", response_model=AskResponse, response_model_exclude_none=True)
async def ask(
    payload: AskRequest,
    session: Session = Depends(get_session),
    agent: Agent = Depends(get_conversational_agent),
    retrieve: Callable[[str, str, int], RetrievalResult] = Depends(get_record_retriever),
) -> AskResponse:
    # The patient comes from the token, checked at login; the model never picks it
    patient_id = session.patient_id
    telemetry.bind_patient(patient_id)
    # Which question of the conversation this is; never its text
    trace.get_current_span().set_attribute("map.chat_turn", sum(m.role == "user" for m in payload.messages))
    deps = PatientContext(
        patient_id=patient_id,
        search_records=lambda question, top_k: retrieve(question, patient_id, top_k),
    )
    try:
        message_history = payload.messages[:-1]
        prompt = payload.messages[-1].content

        pydantic_history = []
        for msg in message_history:
            if msg.role == "user":
                pydantic_history.append(
                    ModelRequest(parts=[UserPromptPart(content=msg.content)])
                )
            else:
                pydantic_history.append(
                    ModelResponse(parts=[TextPart(content=msg.content)])
                )

        result = await agent.run(user_prompt=prompt, message_history=pydantic_history, deps=deps,
                                 usage_limits=USAGE_LIMITS)
    except Exception as error:
        # The user gets a safe message and the trace ID; the log gets the details
        raise RequestFailure(failure_class(error)) from error
    # Patients get only the answer; an admin also gets the tool calls behind it
    if session.role == "admin":
        return AskResponse(response=result.output, tool_calls=tool_calls(result.new_messages()))
    return AskResponse(response=result.output)
