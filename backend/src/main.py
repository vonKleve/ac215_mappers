from contextlib import asynccontextmanager

from fastapi import FastAPI
from pydantic_ai import Agent
from pydantic_ai.models.instrumented import InstrumentationSettings

import api.observability
from agent.map_agent import LANGUAGE_MODEL, MODEL_REQUEST_LIMIT
from agent.stub_model import warn_if_stub
from api.v1.router import api_v1_router
from application import telemetry
from application.settings import check_api_env

SERVICE_NAME = "map-app"

# Before anything logs, so uvicorn's own lines come out as JSON too
telemetry.configure_logging(SERVICE_NAME)
telemetry.configure_tracing(SERVICE_NAME)
# The agent run, each model call (with its tokens) and each tool call become spans. Without
# content: no prompts, answers, tool arguments or tool results, because they hold record text.
Agent.instrument_all(InstrumentationSettings(include_content=False, include_model_request_parameters=False))


@asynccontextmanager
async def lifespan(app: FastAPI):
    check_api_env()   # a missing variable stops the app here, not at the first question
    warn_if_stub(LANGUAGE_MODEL)
    telemetry.log_service_started(SERVICE_NAME, {"language_model": LANGUAGE_MODEL,
                                                 "model_request_limit": MODEL_REQUEST_LIMIT})
    yield
    telemetry.shutdown_tracing()


app = FastAPI(title="Coherent RAG API", lifespan=lifespan, telemetry=api.observability.FASTAPI_TELEMETRY)
app.include_router(api_v1_router)
api.observability.install(app)


@app.get("/health")
def health() -> dict[str, str]:
    """For Cloud Run and Compose: 200 as soon as the app runs. It calls nothing else."""
    return {"status": "ok"}
