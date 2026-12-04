# The evaluation image: map_evaluation and the Tier 1 and Tier 2 (EV-1) question sets, for the
# steps of the Vertex AI pipeline (python -m map_evaluation.pipeline.steps). Built from the repo root:
#   docker build -f evaluation/Dockerfile .
# Pulumi builds and pushes it (infra/src/images.py). kfp is not in it: only `submit` needs kfp.

FROM python:3.14-slim-bookworm AS build

COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /uvx /bin/

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy

# uv needs every workspace member's pyproject.toml to read the shared lockfile
COPY pyproject.toml uv.lock ./
COPY backend/pyproject.toml backend/pyproject.toml
COPY evaluation/pyproject.toml evaluation/pyproject.toml

# Dependencies first (better layer caching), then the package itself, not editable
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --package map-evaluation --no-default-groups --no-install-workspace
COPY evaluation/src evaluation/src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --package map-evaluation --no-default-groups --no-editable


FROM python:3.14-slim-bookworm

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONUNBUFFERED=1

COPY --from=build /app/.venv /app/.venv
COPY evaluation/datasets/tier1.v2.jsonl datasets/tier1.v2.jsonl
COPY evaluation/datasets/ev-1.jsonl datasets/ev-1.jsonl
# The MedlinePlus pages MAP's look_up_medlineplus tool reads: Tier 2 checks page links against them,
# and the judge reads the linked pages' text (map_evaluation.citations.medlineplus_pages)
COPY backend/src/agent/medlineplus_snapshot.json medlineplus_snapshot.json
ENV MEDLINEPLUS_SNAPSHOT=/app/medlineplus_snapshot.json

# The commit the image was built from, for the W&B runs (map_evaluation.tracking.git_commit). Last,
# because it changes with every commit
ARG GIT_COMMIT=""
ENV MAP_GIT_COMMIT=${GIT_COMMIT}
