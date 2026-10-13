from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from pydantic_ai import Agent

from app.api.dependencies import get_conversational_agent


router = APIRouter(prefix="/agent", tags=["Agent"])


class AgentApiRequest(BaseModel):
    prompt: str


class AgentApiResponse(BaseModel):
    result: str


@router.post("/ask", response_model=AgentApiResponse)
async def ask_agent(
    payload: AgentApiRequest,
    agent: Agent = Depends(get_conversational_agent)
    
    ):
    try:
        result = await agent.run(payload.prompt)
        return AgentApiResponse(result=result.output)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


    
