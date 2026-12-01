"""Artifact Registry for the images, and the buckets for the FHIR bundles and the pipeline."""
import pulumi
import pulumi_gcp as gcp

from apis import after_apis
from config import project, protect, region

image_registry = gcp.artifactregistry.Repository(
    "map-registry",
    repository_id="map",
    format="DOCKER",
    location=region,
    opts=after_apis
)
# the prefix of every image name, e.g. us-east1-docker.pkg.dev/ac215-map/map
registry_url = pulumi.Output.concat(region, "-docker.pkg.dev/", project, "/", image_registry.repository_id)

def get_create_bucket(suffix: str, versioning: bool = False) -> gcp.storage.Bucket:
    return gcp.storage.Bucket(
        suffix, name=f"{project}-{suffix}", location=region.upper(),
        # only when asked, so the existing buckets show no change in a pulumi up
        versioning={"enabled": True} if versioning else None,
        uniform_bucket_level_access=True, # access decided by IAM on bucket lvl
        public_access_prevention="enforced", # no public access
        force_destroy=not protect # destroy deletes the files too, only in a teardown
    )

data_bucket = get_create_bucket("data-bundles")
pipeline_bucket = get_create_bucket("pipeline-artifacts")
# The patients' uploaded FHIR JSON files, at patients/<patient id>/<upload id>/<file name>.
# Private like the others; only the app's service account reads and writes it.
uploads_bucket = get_create_bucket("patient-uploads")
# The feature flags file (FEATURE_FLAGS in cloud_run.py), written by operators and read by the app.
# Versioned, so every switch stays in the history. Pulumi creates the bucket, not the file.
config_bucket = get_create_bucket("app-config", versioning=True)
