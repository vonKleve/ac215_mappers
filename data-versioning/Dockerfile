# DVC command-line container for versioning the raw data (data/raw).
# Modeled on the class data-versioning demo, minus gcsfuse: our data lives on
# local disk, not in the bucket, so no FUSE mount or --privileged is needed.
#
# Use it through compose (it is not started by `docker compose up`):
#   docker compose run --rm -T dvc dvc status
#   docker compose run --rm -T dvc dvc pull
FROM python:3.12-slim-bookworm

# git: DVC reads the repo's history (tags, .gitignore) for diff, status and pull
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

# DVC with the Google Cloud Storage plugin, pinned so everyone runs the same version
RUN pip install --no-cache-dir "dvc[gs]==3.67.1"

# The repo is bind-mounted at /app and owned by the host user; tell git that's fine
RUN git config --system --add safe.directory /app

WORKDIR /app
CMD ["bash"]
