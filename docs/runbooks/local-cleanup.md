# Clean up MAP locally

This runbook stops MAP on your machine and frees what it uses, in five levels from lightest to most thorough. Stop at the level that does the job: each one includes the ones before it. Run the commands from the repo root.

Every command touches only MAP. Don't use `docker system prune -a --volumes` instead: it also deletes the containers, images and volumes of every other project on the machine.

| Level | What it removes | Space freed, measured on 8 December 2026 | How to get it back |
|---|---|---|---|
| [1. Stop the stack](#1-stop-the-stack) | MAP's containers | none | `docker compose up -d` |
| [2. Delete the local data](#2-delete-the-local-data) | The database volume: HAPI's records, the record index, sign-up patients | about 3.4 GB | Load the demo patients again ([local.md](local.md), step 2) |
| [3. Delete images and build cache](#3-delete-images-and-build-cache) | MAP's Docker images, the test stacks' images, the build cache | about 6 GB, plus up to 3 GB of cache | The next `docker compose up -d --build` rebuilds them |
| [4. Delete generated files in the repo](#4-delete-generated-files-in-the-repo) | Python environments, `node_modules`, builds, test reports, ingestion's output | about 1.3 GB | `uv sync`, `npm ci` |
| [5. Clean up outside the repo](#5-clean-up-outside-the-repo) | Playwright's browsers, the Kubernetes context, Pulumi's plugins, Google sign-ins, keys | about 1.2 GB, plus the sign-ins | Reinstall, sign in again |

## 1. Stop the stack

This stops and removes MAP's containers, including the trace viewer and the one-off `seed` and `tools` containers. The data stays in its volume.

```bash
docker compose -f compose.yaml -f compose.observability.yaml --profile seed --profile tools down
```

## 2. Delete the local data

`-v` also deletes the volume `ac215_mappers_postgres_data`: HAPI's records, the record index, patients created through sign-up and their uploads. The second command removes the end-to-end test stack, which runs as its own Compose project with its own volume.

```bash
docker compose -f compose.yaml -f compose.observability.yaml --profile seed --profile tools down -v
docker compose -p map-e2e -f compose.yaml -f compose.ci.yaml down -v
```

## 3. Delete images and build cache

```bash
# images Compose built for MAP (ac215_mappers-app, -frontend, -ingestion, -synthea-generator)
docker compose -f compose.yaml --profile seed --profile tools down --rmi local
# images of the CI and end-to-end stacks, and of manual frontend builds
docker image rm map-ci-app map-ci-frontend map-e2e-app map-e2e-frontend map-frontend:test map-frontend:latest
# the images MAP pulls; skip this line if another project uses them
docker image rm pgvector/pgvector:pg18 hapiproject/hapi:v8.12.0-1
```

`docker image rm` reports the images that are already gone; that is harmless.

Two caches remain, and both are shared:

- `docker builder prune` empties the build cache of Docker's default builder, for every project.
- Pulumi builds the cloud images in its own buildx builder. `docker buildx ls` lists it; `docker buildx rm <name>` deletes it and its cache. The next `pulumi up` creates a new one, and its first build is slower.

## 4. Delete generated files in the repo

None of these files is tracked by git; each comes back with the command in its comment.

```bash
rm -rf .venv backend/.venv evaluation/.venv infra/.venv          # uv sync (in each folder)
rm -rf frontend/node_modules frontend/dist                         # cd frontend && npm ci && npm run build
rm -rf e2e/node_modules e2e/test-results e2e/playwright-report     # cd e2e && npm ci
rm -rf .pytest_cache htmlcov .coverage coverage.xml                # the next test run
rm -rf data/processed                                              # the ingestion job writes it again
```

Keep `data/raw`, `data/models` and `data/tools` unless you need the space. `data/raw` comes back with `dvc pull` ([data-versioning/README.md](../../data-versioning/README.md)); the other two are downloaded again on first use, which takes several minutes.

## 5. Clean up outside the repo

Do this when you are done with MAP on this machine. Some of these are shared with other projects; the notes say which.

- Playwright's browsers, about 1.2 GB, shared with any other Playwright project: `rm -rf ~/Library/Caches/ms-playwright`. `npx playwright install chromium` brings Chromium back.
- The Kubernetes context that `gcloud container clusters get-credentials` added:

  ```bash
  kubectl config delete-context gke_ac215-map_us-east1_map
  kubectl config delete-cluster gke_ac215-map_us-east1_map
  kubectl config delete-user gke_ac215-map_us-east1_map
  ```

- Pulumi's sign-in to the state bucket: `pulumi logout gs://ac215-map-pulumi`. Its provider plugins, shared with every Pulumi project: `pulumi plugin rm --all --yes`.
- uv's package cache, shared with every uv project: `uv cache clean`.
- Google sign-ins, used by every project on this machine: `gcloud auth application-default revoke`, then `gcloud auth revoke <your account>`.
- The keys in `../secrets/`: the Gemini API key and the service-account key for the DVC bucket. Deleting the files does not disable the keys, so revoke them first where they were created: the Gemini key in Google AI Studio, the service-account key by its owner in the DVC bucket's project.

## Check

```bash
docker ps -a --filter name=postgres-dev --filter name=map- --filter name=app-dev --filter name=synthea   # no MAP containers
docker volume ls --filter name=ac215_mappers --filter name=map-e2e                                    # no MAP volumes
docker system df                                                                                      # what Docker still holds
git status --short                                                                                    # nothing tracked was deleted
```
