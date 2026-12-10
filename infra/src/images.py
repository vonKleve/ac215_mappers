"""The images, built for amd64 (what Cloud Run and the VM run) and pushed to Artifact Registry.

`pulumi up` builds and pushes them before Cloud Run changes, so a failed build stops the update.
`pulumi preview` doesn't build them, because the provider skips the preview build of an image it
pushes: a changed image shows as an update, and its digest as unknown. An image is rebuilt only
when its build context changes, and Cloud Run runs it by digest (`ref`), so a new revision starts
only when the image does.
"""
import os
import subprocess

import pulumi
import pulumi_docker_build as docker_build
import pulumi_gcp as gcp

from config import region
from storage import registry_url

HAPI_VERSION = "v8.12.0-1"

# Pushed with Pulumi's own Google credentials, so Docker needs no login or credential helper
registries = [docker_build.RegistryArgs(
    address=f"{region}-docker.pkg.dev",
    username="oauth2accesstoken",
    password=pulumi.Output.secret(gcp.organizations.get_client_config_output().access_token),
)]

def get_create_backend_image(target: str) -> docker_build.Image:
    """A target of backend/Dockerfile, built from the repo root like `docker build -f backend/Dockerfile .`

    Paths are relative to src/, where Pulumi runs the program."""
    return docker_build.Image(
        f"{target}-image",
        context=docker_build.BuildContextArgs(location="../.."),
        dockerfile=docker_build.DockerfileArgs(location="../../backend/Dockerfile"),
        target=target,
        platforms=[docker_build.Platform.LINUX_AMD64],
        tags=[pulumi.Output.concat(registry_url, "/", target, ":latest")],
        push=True,
        registries=registries,
    )

app_image = get_create_backend_image("app")
ingestion_image = get_create_backend_image("ingestion")

# The VM can't reach Docker Hub, so HAPI's image is copied into the registry (hapi/Dockerfile)
hapi_image_name = pulumi.Output.concat(registry_url, "/hapi:", HAPI_VERSION)
hapi_image = docker_build.Image(
    "hapi-image",
    context=docker_build.BuildContextArgs(location="../hapi"),
    build_args={"HAPI_VERSION": HAPI_VERSION},
    platforms=[docker_build.Platform.LINUX_AMD64],
    tags=[hapi_image_name],
    push=True,
    registries=registries,
)

# The React app behind nginx (frontend/Dockerfile), which serves the build and forwards the UI's API routes
frontend_image = docker_build.Image(
    "frontend-image",
    context=docker_build.BuildContextArgs(location="../../frontend"),
    dockerfile=docker_build.DockerfileArgs(location="../../frontend/Dockerfile"),
    platforms=[docker_build.Platform.LINUX_AMD64],
    tags=[pulumi.Output.concat(registry_url, "/frontend:latest")],
    push=True,
    registries=registries,
)


def git_commit() -> str:
    """The working tree's commit, "+dirty" with uncommitted changes, so W&B runs name the code they ran.

    CD sets MAP_GIT_COMMIT to the commit it deploys. It may change Pulumi.dev.yaml, to keep a paused
    stack paused, and that is a setting, not code."""
    if commit := os.environ.get("MAP_GIT_COMMIT"):
        return commit

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], capture_output=True, text=True, timeout=5, check=False).stdout.strip()
    commit = git("rev-parse", "--short", "HEAD")
    return f"{commit}+dirty" if commit and git("status", "--porcelain", "--untracked-files=no") else commit


# The evaluation pipeline's steps (evaluation/Dockerfile). Vertex AI runs it by digest (`ref`), which
# `submit` reads from the stack outputs. A new commit rebuilds it, because the commit is a build arg
evaluation_image = docker_build.Image(
    "evaluation-image",
    context=docker_build.BuildContextArgs(location="../.."),
    dockerfile=docker_build.DockerfileArgs(location="../../evaluation/Dockerfile"),
    build_args={"GIT_COMMIT": git_commit()},
    platforms=[docker_build.Platform.LINUX_AMD64],
    tags=[pulumi.Output.concat(registry_url, "/evaluation:latest")],
    push=True,
    registries=registries,
)
