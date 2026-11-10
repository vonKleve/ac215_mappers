from contextlib import asynccontextmanager

from fastapi import FastAPI

import api.observability
from agent.map_agent import LANGUAGE_MODEL
from api.v1.router import api_v1_router
from application import telemetry
from application.settings import check_api_env

SERVICE_NAME = "map-app"

# Before anything logs, so uvicorn's own lines come out as JSON too
telemetry.configure_logging(SERVICE_NAME)


@asynccontextmanager
async def lifespan(app: FastAPI):
    check_api_env()   # a missing variable stops the app here, not at the first question
    telemetry.log_service_started(SERVICE_NAME, {"language_model": LANGUAGE_MODEL})
    yield


app = FastAPI(title="Coherent RAG API", lifespan=lifespan)
app.include_router(api_v1_router)
api.observability.install(app)


@app.get("/health")
def health() -> dict[str, str]:
    """For Cloud Run and Compose: 200 as soon as the app runs. It calls nothing else."""
    return {"status": "ok"}
