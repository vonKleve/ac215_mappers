# Two images from one Dockerfile, picked with --target (compose.yaml sets it):
#   ingestion  the data job (python -m cli.ingest): shared deps + the "ingestion" group
#   app        the API (FastAPI):                  shared deps + the "api" group
# Both contain the same backend code and the same embedding model (the "model" stage);
# only the installed dependencies differ.
# `app` is the last stage, so a plain `docker build` still builds the API.

FROM python:3.14-slim-bookworm AS build-base

# Copy uv binary from official Astral image (pinned for reproducible builds)
COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /uvx /bin/

WORKDIR /app

# Enable bytecode compilation and enable uv cache
ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy

# uv needs every workspace member's pyproject.toml to read the shared lockfile.
COPY pyproject.toml uv.lock ./
COPY backend/pyproject.toml backend/pyproject.toml
COPY frontend/pyproject.toml frontend/pyproject.toml
COPY evaluation/pyproject.toml evaluation/pyproject.toml


FROM build-base AS model

# The embedding models (MiniLM about 90 MB, bge-base about 210 MB), downloaded at build time so
# containers never fetch them; EMBEDDING_MODEL in the env picks the one that runs (compose.bge.yaml).
# fastembed is a shared dependency, so the groups are not needed. Only a lockfile change
# reruns this stage.
ARG EMBEDDING_MODELS="sentence-transformers/all-MiniLM-L6-v2 BAAI/bge-base-en-v1.5"
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --package map-backend --no-default-groups --no-install-workspace
RUN .venv/bin/python -c "import os; from fastembed import TextEmbedding; \
[TextEmbedding(name, cache_dir='/models') for name in os.environ['EMBEDDING_MODELS'].split()]"


FROM build-base AS build-ingestion

# Install dependencies first (better layer caching), then the backend itself
# (not editable, so the final stage needs only the venv, not the source tree)
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --package map-backend --no-default-groups --group ingestion --no-install-workspace
COPY backend/src backend/src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --package map-backend --no-default-groups --group ingestion --no-editable


FROM build-base AS build-app

# Same as build-ingestion, with the "api" group instead
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --package map-backend --no-default-groups --group api --no-install-workspace
COPY backend/src backend/src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --package map-backend --no-default-groups --group api --no-editable


FROM python:3.14-slim-bookworm AS runtime

WORKDIR /app

# Set PATH to use virtual environment packages directly
ENV PATH="/app/.venv/bin:$PATH"

# The embedding model; MODEL_CACHE_DIR must be /models. Copied before the venv, so a code
# change does not copy it again. HF_HUB_OFFLINE: if the model is not there, fail instead of
# downloading it at run time
COPY --from=model /models /models
ENV HF_HUB_OFFLINE=1


FROM runtime AS ingestion

# Copy built virtual environment (dependencies and backend code) from builder stage
COPY --from=build-ingestion /app/.venv /app/.venv

# Reads data/raw and writes data/processed relative to /app (mount ./data there)
CMD ["python", "-m", "cli.ingest", "all"]


FROM runtime AS app

# Copy built virtual environment (dependencies and backend code) from builder stage
COPY --from=build-app /app/.venv /app/.venv

EXPOSE 8000

# uvicorn's own access log is off: the app logs each request as JSON, without the health checks
# (api/observability.py)
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
