"""The signed-in patient's own records and chat.

Every route takes the patient from the session token (X-MAP-Session), never from the request,
so a client cannot read or ask about another patient by changing a field.
"""
from collections.abc import Callable
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from opentelemetry import trace
from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, ModelRequest, ModelResponse, TextPart, UserPromptPart
from starlette.concurrency import run_in_threadpool

from agent.map_agent import USAGE_LIMITS, PatientContext, failure_class
from api.dependencies import get_conversational_agent, get_record_retriever, get_session, require_chat_enabled
from api.observability import RequestFailure
from application import daily_limit, patients, records, telemetry
from application.sessions import Session
from domains.observability import ErrorClass
from domains.retrieval.errors import DatabaseUnavailableError
from domains.retrieval.models import RetrievalResult

router = APIRouter(prefix="/me", tags=["Me"])

NO_RECORDS_YET = ("There are no records in your file yet, so I can't answer questions about it. "
                  "Once records are added to your file, ask me again.")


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


class AskResponse(BaseModel):
    response: str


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


@router.post("/ask", response_model=AskResponse, dependencies=[Depends(require_chat_enabled)])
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
    if not patients.has_records(patient_id):
        # A new sign-up patient: a fixed answer, without a model call
        trace.get_current_span().set_attribute("map.no_records", True)
        return AskResponse(response=NO_RECORDS_YET)
    # Count the question before the model is called, because the call is what costs money
    try:
        allowed = await run_in_threadpool(daily_limit.take_question)
    except DatabaseUnavailableError as error:
        raise RequestFailure(error.error_class) from error
    if not allowed:
        raise RequestFailure(ErrorClass.DAILY_LIMIT)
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
    return AskResponse(response=result.output)
