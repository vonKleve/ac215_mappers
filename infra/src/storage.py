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

def get_create_bucket(suffix: str) -> gcp.storage.Bucket:
    return gcp.storage.Bucket(
        suffix, name=f"{project}-{suffix}", location=region.upper(),
        uniform_bucket_level_access=True, # access decided by IAM on bucket lvl
        public_access_prevention="enforced", # no public access
        force_destroy=not protect # destroy deletes the files too, only in a teardown
    )

data_bucket = get_create_bucket("data-bundles")
pipeline_bucket = get_create_bucket("pipeline-artifacts")
# The patients' uploaded FHIR JSON files, at patients/<patient id>/<upload id>/<file name>.
# Private like the others; only the app's service account reads and writes it.
uploads_bucket = get_create_bucket("patient-uploads")
