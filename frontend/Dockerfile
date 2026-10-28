FROM python:3.14-slim-bookworm AS build

# Copy uv binary from official Astral image (pinned for reproducible builds)
COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /uvx /bin/

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy

# Install only the frontend's dependencies from the shared lockfile. uv needs
# every workspace member's pyproject.toml to read it.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=backend/pyproject.toml,target=backend/pyproject.toml \
    --mount=type=bind,source=frontend/pyproject.toml,target=frontend/pyproject.toml \
    --mount=type=bind,source=evaluation/pyproject.toml,target=evaluation/pyproject.toml \
    uv sync --frozen --no-dev --package map-frontend


FROM python:3.14-slim-bookworm

WORKDIR /app

COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH"

COPY frontend/src/app.py ./app.py

EXPOSE 8501

CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501"]
