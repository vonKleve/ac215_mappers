from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRequest, ModelResponse, TextPart, UserPromptPart

from agent.map_agent import PatientContext
from api.dependencies import get_conversational_agent, get_patient_directory, get_record_retriever
from domains.retrieval.models import RetrievalResult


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
def list_patients(directory: dict[str, str] = Depends(get_patient_directory)) -> list[PatientOption]:
    """The patients one can chat about: those in the served dataset (RAG_DATASET_ID)."""
    options = [PatientOption(patient_id=pid, label=label) for pid, label in directory.items()]
    return sorted(options, key=lambda option: option.label)


@router.post("/ask", response_model=AskAgentApiResponse)
async def ask_agent(
    payload: AskAgentApiRequest,
    agent: Agent = Depends(get_conversational_agent),
    directory: dict[str, str] = Depends(get_patient_directory),
    retrieve: Callable[[str, str, int], RetrievalResult] = Depends(get_record_retriever),
) -> AskAgentApiResponse:
    # The patient comes from the request and is checked here; the model never picks it
    patient_id = payload.patient_id
    if patient_id not in directory:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="No such patient in the served dataset.")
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
        return AskAgentApiResponse(response=result.output)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
