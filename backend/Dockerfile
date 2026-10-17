FROM python:3.14-slim-bookworm AS build

# Copy uv binary from official Astral image (pinned for reproducible builds)
COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /uvx /bin/

WORKDIR /app

# Enable bytecode compilation and enable uv cache
ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy

# Install dependencies first (better layer caching). uv needs every workspace
# member's pyproject.toml to read the shared lockfile.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=backend/pyproject.toml,target=backend/pyproject.toml \
    --mount=type=bind,source=frontend/pyproject.toml,target=frontend/pyproject.toml \
    uv sync --frozen --no-dev --package map-backend --no-install-workspace

COPY pyproject.toml uv.lock ./
COPY backend/pyproject.toml backend/pyproject.toml
COPY frontend/pyproject.toml frontend/pyproject.toml
COPY backend/src backend/src

# Install the backend itself into the venv (not editable, so the runtime stage
# needs only the venv, not the source tree)
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package map-backend --no-editable


FROM python:3.14-slim-bookworm

WORKDIR /app

# Copy built virtual environment (dependencies and backend code) from builder stage
COPY --from=build /app/.venv /app/.venv

# Set PATH to use virtual environment packages directly
ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8000

CMD ["fastapi", "run", "--entrypoint", "main:app", "--host", "0.0.0.0", "--port", "8000"]
