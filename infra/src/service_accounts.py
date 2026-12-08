"""One service account per workload, and everything each one may read or do. Nothing else is
granted, so this file is the whole access list, except for grants kept next to what they open: who may
call app or run the ingestion job (cloud_run.py), and the cluster's Kubernetes accounts that act as
map-app and map-ingestion (k8s_base.py)."""
import pulumi_gcp as gcp

from apis import after_apis
from config import project, region
from secret_store import (admin_password_secret, database_url, demo_patient_password_secret, hapi_db_password,
                          session_secret, wandb_secret)
from storage import config_bucket, data_bucket, image_registry, pipeline_bucket, uploads_bucket

def get_create_service_account(account_id: str, description: str) -> gcp.serviceaccount.Account:
    return gcp.serviceaccount.Account(
        resource_name=account_id,
        account_id=account_id,
        display_name=description,
        opts=after_apis
    )

app_sa = get_create_service_account("map-app", "MAP API on Cloud Run")
ingestion_sa = get_create_service_account("map-ingestion", "MAP ingestion job")
pipeline_sa = get_create_service_account("map-pipeline", "MAP Vertex AI pipeline")
hapi_sa = get_create_service_account("map-hapi-vm", "MAP HAPI VM")
# Its only grant is calling app, in cloud_run.py next to it
frontend_sa = get_create_service_account("map-frontend", "MAP frontend on Cloud Run")

# grant secret access right in IAM; Cloud Run reads the secrets as it starts a container, so
# app and the job wait for these grants
secret_access = [
    gcp.secretmanager.SecretIamMember(
        name, secret_id=secret_id, role="roles/secretmanager.secretAccessor", member=account.member
    )
    for name, secret_id, account in [
        ("app-reads-database-url", database_url.id, app_sa),
        ("app-reads-session-secret", session_secret.id, app_sa),
        ("app-reads-admin-password", admin_password_secret.id, app_sa),
        ("app-reads-demo-patient-password", demo_patient_password_secret.id, app_sa),
        ("ingestion-reads-database-url", database_url.id, ingestion_sa),
        ("hapi-reads-db-password", hapi_db_password.id, hapi_sa)
    ]
]

# grant access to bucket
bucket_access = [
    gcp.storage.BucketIAMMember(name, bucket=target.name, role=role, member=account.member)
    for name, target, role, account in [
        ("ingestion-reads-bundles", data_bucket, "roles/storage.objectViewer", ingestion_sa),
        ("pipeline-reads-bundles", data_bucket, "roles/storage.objectViewer", pipeline_sa),
        ("pipeline-wrties-artifacts", pipeline_bucket, "roles/storage.objectAdmin", pipeline_sa),
        # POST /me/documents keeps the original file; DELETE removes it
        ("app-keeps-uploads", uploads_bucket, "roles/storage.objectAdmin", app_sa),
        # the app only reads its flags; operators write them with their own accounts
        ("app-reads-feature-flags", config_bucket, "roles/storage.objectViewer", app_sa),
    ]
]

# hapi writes logs and pulls the image
gcp.projects.IAMMember("hapi-writes-logs", project=project, role="roles/logging.logWriter", member=hapi_sa.member)
# app calls Gemini on Vertex AI (LANGUAGE_MODEL in env/app.yaml); app waits for this grant
vertex_access = gcp.projects.IAMMember("app-calls-vertex-ai", project=project, role="roles/aiplatform.user", member=app_sa.member)
# app sends its traces to Cloud Trace (OTEL_TRACES_EXPORTER in env/app.yaml)
gcp.projects.IAMMember("app-writes-traces", project=project, role="roles/cloudtrace.agent", member=app_sa.member)
gcp.artifactregistry.RepositoryIamMember(
    "hapi-pulls-images", repository=image_registry.name, location=region,
    role="roles/artifactregistry.reader", member=hapi_sa.member
)

gcp.projects.IAMMember("pipeline-runs-vertex", project=project, role="roles/aiplatform.user", member=pipeline_sa.member)
# The evaluation pipeline (evaluation/src/map_evaluation/pipeline). Calling app and running the
# ingestion job are granted in cloud_run.py, next to them
if wandb_secret is not None:
    gcp.secretmanager.SecretIamMember(
        "pipeline-reads-wandb-key", secret_id=wandb_secret.id, role="roles/secretmanager.secretAccessor",
        member=pipeline_sa.member
    )
# select and evaluate log in as the admin
gcp.secretmanager.SecretIamMember(
    "pipeline-reads-admin-password", secret_id=admin_password_secret.id,
    role="roles/secretmanager.secretAccessor", member=pipeline_sa.member
)
# Tier 2's ask step logs in as each demo patient, as a patient would
gcp.secretmanager.SecretIamMember(
    "pipeline-reads-demo-patient-password", secret_id=demo_patient_password_secret.id,
    role="roles/secretmanager.secretAccessor", member=pipeline_sa.member
)
# follows the ingestion job's execution until it ends (read-only)
gcp.projects.IAMMember("pipeline-follows-run-jobs", project=project, role="roles/run.viewer", member=pipeline_sa.member)
# signs its own identity token for app, in case Vertex AI's metadata server serves none
gcp.serviceaccount.IAMMember(
    "pipeline-signs-id-tokens", service_account_id=pipeline_sa.name,
    role="roles/iam.serviceAccountTokenCreator", member=pipeline_sa.member
)
