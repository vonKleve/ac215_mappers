"""The Cloud Run workloads: the app service (MAP's API), the frontend service and the ingestion job.

They run images from images.py with their environment from infra/env/*.yaml, read their secrets from
Secret Manager, and reach HAPI and Cloud SQL through the subnet (Direct VPC egress).
"""
import re
from pathlib import Path

import pulumi
import pulumi_gcp as gcp
import yaml

from apis import apis
from config import app_invokers, paused, project, region
from hapi_vm import fhir_server_url
from images import app_image, frontend_image, ingestion_image
from network import network, subnet
from secret_store import admin_password_secret, database_url, demo_patient_password_secret, secret_versions, session_secret
from service_accounts import app_sa, bucket_access, frontend_sa, ingestion_sa, pipeline_sa, secret_access, vertex_access
from storage import config_bucket, data_bucket, uploads_bucket

ENV_DIR = Path(__file__).parent.parent / "env"
# The feature flags file in the config bucket; FEATURE_FLAGS and the stack output share this URI
feature_flags = pulumi.Output.concat("gs://", config_bucket.name, "/flags.json")

def env_values(name: str, extra: dict[str, pulumi.Input[str]] | None = None) -> dict[str, pulumi.Input[str]]:
    """A container's environment without its secrets: env/<name>.yaml, HAPI's URL, the project (log
    lines name their trace in it), and `extra` (values only Pulumi knows, like a bucket name).
    The cluster's ConfigMap (k8s_base.py) holds the same values."""
    return {**yaml.safe_load((ENV_DIR / f"{name}.yaml").read_text()), "FHIR_SERVER_URL": fhir_server_url,
            "GOOGLE_CLOUD_PROJECT": project, **(extra or {})}

def env_vars(name: str, secrets: dict[str, pulumi.Input[str]],
             extra: dict[str, pulumi.Input[str]] | None = None) -> list[dict]:
    """A Cloud Run container's environment: env_values() and each secret's latest version."""
    return ([{"name": key, "value": value} for key, value in env_values(name, extra).items()]
            + [{"name": key, "value_source": {"secret_key_ref": {"secret": secret_id, "version": "latest"}}}
               for key, secret_id in secrets.items()])

# Direct VPC egress: HAPI and Cloud SQL are reached over private IPs, the rest (Vertex AI) as usual
vpc_access = {
    "network_interfaces": [{"network": network.name, "subnetwork": subnet.name}],
    "egress": "PRIVATE_RANGES_ONLY",
}

# ------- the app service -------

# app's values that only Pulumi knows; the cluster's ConfigMap (k8s_base.py) has them too
app_extra_env = {"UPLOADS_BUCKET": uploads_bucket.name, "FEATURE_FLAGS": feature_flags}

app_service = gcp.cloudrunv2.Service(
    "app",
    name="app",
    location=region,
    deletion_protection=False, # pulumi destroy may delete it; it holds no data
    template={
        "service_account": app_sa.email,
        "scaling": {"max_instance_count": 2},
        "vpc_access": vpc_access,
        "containers": [{
            "image": app_image.ref, # by digest
            "ports": {"container_port": 8000},
            "resources": {"limits": {"cpu": "2", "memory": "4Gi"}},
            "envs": env_vars("app", {
                "DATABASE_URL": database_url.secret_id,
                "SESSION_SECRET": session_secret.secret_id,
                "ADMIN_PASSWORD": admin_password_secret.secret_id,
                "DEMO_PATIENT_PASSWORD": demo_patient_password_secret.secret_id,
            }, app_extra_env),
            # /health answers as soon as the app runs; 12 tries, 5 s apart, cover a cold start
            "startup_probe": {
                "http_get": {"path": "/health", "port": 8000},
                "period_seconds": 5,
                "failure_threshold": 12,
            },
        }],
    },
    opts=pulumi.ResourceOptions(depends_on=[*apis, *secret_access, *secret_versions, vertex_access, *bucket_access]),
)

# IAM only: there is no allUsers member, so Cloud Run refuses a caller without the invoker role
for member in app_invokers:
    gcp.cloudrunv2.ServiceIamMember(
        f"app-invoker-{re.sub(r'[^a-z0-9]+', '-', member.lower())}",
        name=app_service.name, location=region, role="roles/run.invoker", member=member
    )
# the evaluation pipeline lists the patients and runs the record search
gcp.cloudrunv2.ServiceIamMember(
    "pipeline-calls-app", name=app_service.name, location=region, role="roles/run.invoker",
    member=pipeline_sa.member
)

# nginx in frontend calls app with its own identity token (frontend_sa)
gcp.cloudrunv2.ServiceIamMember(
    "frontend-calls-app", name=app_service.name, location=region, role="roles/run.invoker",
    member=frontend_sa.member
)

# ------- the frontend service -------

# The URL of app is both nginx's upstream and the audience of the identity token it sends
frontend_service = gcp.cloudrunv2.Service(
    "frontend",
    name="frontend",
    location=region,
    deletion_protection=False, # pulumi destroy may delete it; it holds no data
    template={
        "service_account": frontend_sa.email,
        "scaling": {"max_instance_count": 2},
        # no VPC access: it calls the public HTTPS URL of app
        "containers": [{
            "image": frontend_image.ref, # by digest
            "ports": {"container_port": 8080},
            "resources": {"limits": {"cpu": "1", "memory": "512Mi"}},
            "envs": [
                {"name": "API_UPSTREAM", "value": app_service.uri},
                {"name": "ID_TOKEN_AUDIENCE", "value": app_service.uri},
            ],
            "startup_probe": {
                "http_get": {"path": "/health", "port": 8080},
                "period_seconds": 5,
                "failure_threshold": 6,
            },
        }],
    },
    opts=pulumi.ResourceOptions(depends_on=[*apis]),
)

# Public: the login page must open in any browser. app stays private, because nginx forwards only the
# routes the UI uses, and adds its own identity, so nobody else can reach the rest of app's API.
# Pausing removes this grant, so visitors get Google's 403 page; resuming restores it at the same URL
if not paused:
    gcp.cloudrunv2.ServiceIamMember(
        "frontend-public", name=frontend_service.name, location=region, role="roles/run.invoker",
        member="allUsers"
    )

# ------- the ingestion job -------

# The demo load, as the ingestion service in compose.yaml (keep the two in sync): 5 of the
# 20 patients of synthea-boston-v2, as dataset synthea-boston-v2-demo (RAG_DATASET_ID of app)
INGEST_ARGS = [
    "-m", "cli.ingest", "all",
    "--fhir-dir", "data/raw/synthea-boston-v2/fhir",
    "--dataset", "synthea-boston-v2-demo",
    "--patients",
    "bff9d9d5-ee3d-d852-9c67-36d8361a4a4a",  # Rosario Ortiz: lab trends (LDL, HbA1c), hypertension
    "ba419d35-0dfe-8af7-347c-eebf02485a56",  # Corie Greenholt: several chronic conditions
    "aee7bbe1-0c45-c028-1e62-1f4cdb30c273",  # Antonia Garibay: a child, no cholesterol results
    "c86c400e-ff88-a1e3-2e23-caa4d8311f47",  # Herschel Greenfelder: the thinnest record
    "35b353dd-402b-571a-d67a-af0a104d0854",  # Karina Runolfsson: emphysema, inhalers
]

# pulumi up only defines the job; it runs when started by hand (see README.md). The bundles
# bucket is mounted read-only at data/raw; the job writes data/processed in memory, which
# counts against the memory limit. A failed run is rerun by hand: it skips what is done
ingestion_job = gcp.cloudrunv2.Job(
    "ingestion",
    name="ingestion",
    location=region,
    deletion_protection=False, # pulumi destroy may delete it; it holds no data
    template={"template": {
        "service_account": ingestion_sa.email,
        "max_retries": 0,
        "timeout": "3600s",
        "vpc_access": vpc_access,
        "volumes": [{"name": "bundles", "gcs": {"bucket": data_bucket.name, "read_only": True}}],
        "containers": [{
            "image": ingestion_image.ref, # by digest
            "commands": ["python"],
            "args": INGEST_ARGS,
            # 4 GiB: bge-base is about twice MiniLM's size, and data/processed is in memory too
            "resources": {"limits": {"cpu": "2", "memory": "4Gi"}},
            "envs": env_vars("ingestion", {"DATABASE_URL": database_url.secret_id}),
            "volume_mounts": [{"name": "bundles", "mount_path": "/app/data/raw"}],
        }],
    }},
    opts=pulumi.ResourceOptions(depends_on=[*apis, *secret_access, *secret_versions, *bucket_access]),
)

# the evaluation pipeline starts the job as defined here; Invoker can't pass overrides, so a run
# never adds --force or --reset
gcp.cloudrunv2.JobIamMember(
    "pipeline-runs-ingestion", name=ingestion_job.name, location=region, role="roles/run.invoker",
    member=pipeline_sa.member
)
