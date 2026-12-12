"""What the cluster's workloads share, in the namespace `map`: their Kubernetes service accounts, the
app's environment (a ConfigMap) and the app's secrets (a Secret).

Each Kubernetes account acts as a Google service account from service_accounts.py (Workload
Identity), so a pod gets the same access as the Cloud Run workload it replaces, without a key file.
Everything here deploys through the cluster's provider (gke.py), never through the local kubectl
context.

The ConfigMap and the Secret have no fixed name: Pulumi adds a suffix, as in app-env-1a2b3c4d.
pulumi-kubernetes replaces a ConfigMap or a Secret whenever its data changes, so the replacement gets
a new name, and the Deployment that refers to it rolls out with the new values. With a fixed name,
running pods would keep the old values until they restart.
"""
import pulumi
import pulumi_gcp as gcp
import pulumi_kubernetes as k8s

from cloud_run import app_extra_env, env_values
from config import project
from datasets import live
from gke import cluster, k8s_provider
from secret_store import secret_values
from service_accounts import app_sa, ingestion_sa

NAMESPACE = "map"
in_cluster = pulumi.ResourceOptions(provider=k8s_provider)

namespace = k8s.core.v1.Namespace("map-namespace", metadata={"name": NAMESPACE}, opts=in_cluster)

def get_create_workload_account(name: str, google_account: gcp.serviceaccount.Account) -> k8s.core.v1.ServiceAccount:
    """The Kubernetes service account `name`, which acts as `google_account`."""
    account = k8s.core.v1.ServiceAccount(
        f"{name}-k8s-account",
        metadata={
            "name": name,
            "namespace": namespace.metadata.name,
            # the GKE metadata server hands pods of this account the Google account's tokens
            "annotations": {"iam.gke.io/gcp-service-account": google_account.email},
        },
        opts=in_cluster,
    )
    # ...if the Google account lets it. The pool <project>.svc.id.goog exists once the cluster does
    gcp.serviceaccount.IAMMember(
        f"k8s-{name}-workload-identity",
        service_account_id=google_account.name,
        role="roles/iam.workloadIdentityUser",
        member=f"serviceAccount:{project}.svc.id.goog[{NAMESPACE}/{name}]",
        opts=pulumi.ResourceOptions(depends_on=[cluster]),
    )
    return account

app_account = get_create_workload_account("app", app_sa)
ingestion_account = get_create_workload_account("ingestion", ingestion_sa)

# The same values as the Cloud Run app service's environment, without the secrets, but the live
# dataset: Cloud Run serves the candidate (datasets.py)
app_env = k8s.core.v1.ConfigMap(
    "app-env",
    metadata={"namespace": namespace.metadata.name},
    data=env_values("app", {**app_extra_env, "RAG_DATASET_ID": live.name}),
    opts=in_cluster,
)

# The app's secrets, with the values Pulumi puts in Secret Manager. Pulumi keeps them encrypted in
# its state. In the cluster, whoever may read Kubernetes Secrets in the project can read them:
# Owners and Editors
APP_SECRETS = {
    "DATABASE_URL": "database-url",
    "SESSION_SECRET": "session-secret",
    "ADMIN_PASSWORD": "admin-password",
    "DEMO_PATIENT_PASSWORD": "demo-patient-password",
}
app_secrets = k8s.core.v1.Secret(
    "app-secrets",
    metadata={"namespace": namespace.metadata.name},
    string_data={key: secret_values[secret_id] for key, secret_id in APP_SECRETS.items()},
    opts=in_cluster,
)
