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

from agent.map_agent import PatientContext
from api.dependencies import get_conversational_agent, get_record_retriever, get_session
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
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="The patient records are unavailable (is HAPI running?).") from error
    # A full page may be followed by more; a short one is the last
    next_offset = offset + records.PAGE_SIZE if len(lines) >= records.PAGE_SIZE else None
    return RecordPage(
        resource_type=resource_type, offset=offset, next_offset=next_offset,
        records=[RecordItem(id=line.id, date=line.date, text=line.text) for line in lines],
    )


@router.post("/ask", response_model=AskResponse)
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

        result = await agent.run(user_prompt=prompt, message_history=pydantic_history, deps=deps)
        return AskResponse(response=result.output)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
