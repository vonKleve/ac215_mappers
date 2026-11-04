"""The images, built for amd64 (what Cloud Run and the VM run) and pushed to Artifact Registry.

`pulumi up` builds and pushes them before Cloud Run changes, so a failed build stops the update.
`pulumi preview` doesn't build them, because the provider skips the preview build of an image it
pushes: a changed image shows as an update, and its digest as unknown. An image is rebuilt only
when its build context changes, and Cloud Run runs it by digest (`ref`), so a new revision starts
only when the image does.
"""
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
