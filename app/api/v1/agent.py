from typing import List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from pydantic_ai import Agent, ModelRequest, ModelResponse, UserPromptPart, TextPart

from app.api.dependencies import get_conversational_agent


router = APIRouter(prefix="/agent", tags=["Agent"])


class ChatMessage(BaseModel):
    role: str # 'user' or 'assistant'
    content: str


class AskAgentApiRequest(BaseModel):
    messages: List[ChatMessage]


class AskAgentApiResponse(BaseModel):
    response: str


@router.post("/ask", response_model=AskAgentApiResponse)
async def ask_agent(
    payload: AskAgentApiRequest,
    agent: Agent = Depends(get_conversational_agent)
    ):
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
            message_history=pydantic_history
        )
        return AskAgentApiResponse(response=result.output)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


    
