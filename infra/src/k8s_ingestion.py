"""The ingestion job on the cluster: a suspended CronJob `ingestion` that holds the Job's template. It
never runs on a schedule. A run starts by hand when new data arrives (Kubernetes runbook, step 7):

    kubectl -n map create job ingestion-$(date +%s) --from=cronjob/ingestion

A run does what the Cloud Run job does (cloud_run.py): the same image, command, environment and
resources, as the Kubernetes account `ingestion`, which acts as map-ingestion (k8s_base.py). It loads
the live dataset (env/datasets.yaml), where the Cloud Run job loads the candidate, and skips what HAPI
and pgvector already hold, so a second run changes nothing. The evaluation pipeline starts the Cloud
Run job, not this one.
"""
import pulumi
import pulumi_kubernetes as k8s

from cloud_run import env_values
from datasets import live
from gke import k8s_provider
from images import ingestion_image
from k8s_base import app_secrets, ingestion_account, namespace
from storage import data_bucket

# as the Cloud Run job. data/processed goes to the pod's disk here, not to its memory
RESOURCES = {"cpu": "2", "memory": "4Gi"}

ingestion_cronjob = k8s.batch.v1.CronJob(
    "ingestion-cronjob",
    metadata={"name": "ingestion", "namespace": namespace.metadata.name},
    spec={
        "suspend": True,
        "schedule": "0 0 1 1 *",   # required, but never used while suspended
        "job_template": {"spec": {
            "backoff_limit": 1,               # one retry: the rerun skips what the first run loaded
            "active_deadline_seconds": 3600,  # the Cloud Run job's timeout
            "template": {
                "metadata": {"annotations": {
                    "gke-gcsfuse/volumes": "true",   # adds the Cloud Storage FUSE sidecar
                    "kubectl.kubernetes.io/default-container": "ingestion",   # for kubectl logs
                }},
                "spec": {
                    "service_account_name": ingestion_account.metadata.name,
                    "restart_policy": "Never",
                    "containers": [{
                        "name": "ingestion",
                        "image": ingestion_image.ref,   # by digest
                        "command": ["python"],
                        "args": live.ingest_args(),
                        # only DATABASE_URL from the app's Secret, not app's other secrets
                        "env": [{"name": key, "value": value} for key, value in env_values("ingestion").items()]
                               + [{"name": "DATABASE_URL", "value_from": {"secret_key_ref": {
                                   "name": app_secrets.metadata.name, "key": "DATABASE_URL"}}}],
                        "resources": {"requests": RESOURCES, "limits": RESOURCES},
                        "volume_mounts": [{"name": "bundles", "mount_path": "/app/data/raw", "read_only": True}],
                    }],
                    # The bundles bucket, read-only, with map-ingestion's access (objectViewer).
                    # implicit-dirs: the bucket has no folder objects, and without it gcsfuse shows
                    # no folders, so data/raw/synthea-boston-v2/fhir would look empty
                    "volumes": [{"name": "bundles", "csi": {
                        "driver": "gcsfuse.csi.storage.gke.io",
                        "read_only": True,
                        "volume_attributes": {"bucketName": data_bucket.name, "mountOptions": "implicit-dirs"},
                    }}],
                },
            },
        }},
    },
    opts=pulumi.ResourceOptions(provider=k8s_provider),
)
