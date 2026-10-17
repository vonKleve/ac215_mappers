FROM python:3.14-slim-bookworm AS build

# Copy uv binary from official Astral image
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# Enable bytecode compilation and enable uv cache
ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy

# Install dependencies first (better layer caching)
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-install-project --no-dev

COPY pyproject.toml uv.lock ./
COPY backend/src/ /app/

# Sync project code into the environment
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev


FROM python:3.14-slim-bookworm

WORKDIR /app/src

# Copy built virtual environment from builder stage
COPY --from=build /app/.venv /app/.venv

# COPY with several directory sources copies their *contents*, flattening the
# packages, so each package gets its own COPY to keep api/, domains/, shared/ intact
COPY backend/src/api /app/src/api
COPY backend/src/domains /app/src/domains
COPY backend/src/shared /app/src/shared
COPY backend/src/main.py /app/src/main.py

# Set PATH to use virtual environment packages directly
ENV PATH="/app/.venv/bin:$PATH"
# Set python path so it looks inside /app/src for modules
ENV PYTHONPATH=/app/src

EXPOSE 8000

CMD ["fastapi", "dev", "/app/src/main.py", "--host", "0.0.0.0", "--port", "8000"]
