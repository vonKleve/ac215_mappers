from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRequest, ModelResponse, TextPart, UserPromptPart

from agent.map_agent import PatientContext
from api.dependencies import get_access_scope, get_conversational_agent, get_patient_labels
from domains.retrieval.models import AccessScope


router = APIRouter(prefix="/agent", tags=["Agent"])


class ChatMessage(BaseModel):
    role: str  # 'user' or 'assistant'
    content: str


class AskAgentApiRequest(BaseModel):
    patient_id: str = Field(min_length=1)
    messages: list[ChatMessage] = Field(min_length=1)


class AskAgentApiResponse(BaseModel):
    response: str


class PatientOption(BaseModel):
    patient_id: str
    label: str


@router.get("/patients", response_model=list[PatientOption])
def list_patients(
    access_scope: AccessScope = Depends(get_access_scope),
    labels: dict[str, str] = Depends(get_patient_labels),
) -> list[PatientOption]:
    """The patients this deployment may chat about (DEMO_ALLOWED_PATIENT_IDS), with a readable label."""
    options = [PatientOption(patient_id=pid, label=labels.get(pid, pid))
               for pid in access_scope.allowed_patient_ids]
    return sorted(options, key=lambda option: option.label)


@router.post("/ask", response_model=AskAgentApiResponse)
async def ask_agent(
    payload: AskAgentApiRequest,
    agent: Agent = Depends(get_conversational_agent),
    access_scope: AccessScope = Depends(get_access_scope),
) -> AskAgentApiResponse:
    # The patient comes from the request and is checked here; the model never picks it
    if payload.patient_id not in access_scope.allowed_patient_ids:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Access to the requested patient is not allowed.")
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

        result = await agent.run(
            user_prompt=prompt,
            message_history=pydantic_history,
            deps=PatientContext(patient_id=payload.patient_id),
        )
        return AskAgentApiResponse(response=result.output)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
