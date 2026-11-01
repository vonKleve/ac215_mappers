from contextlib import asynccontextmanager

from fastapi import FastAPI
from api.v1.router import api_v1_router
from application.settings import check_api_env


@asynccontextmanager
async def lifespan(app: FastAPI):
    check_api_env()   # a missing variable stops the app here, not at the first question
    yield


app = FastAPI(title="Coherent RAG API", lifespan=lifespan)
app.include_router(api_v1_router)


@app.get("/health")
def health() -> dict[str, str]:
    """For Cloud Run and Compose: 200 as soon as the app runs. It calls nothing else."""
    return {"status": "ok"}
