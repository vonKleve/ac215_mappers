"""app on the cluster: a Deployment of MAP's API, the Service `app` that frontend's nginx will call
(http://app:8000), and an autoscaler from 1 to 4 replicas on CPU.

Each pod runs the same image as the Cloud Run app service, as the Kubernetes account `app` (so with
map-app's access), with its environment from the ConfigMap and the Secret in k8s_base.py. A new
image or changed settings roll out one new pod before an old one stops.

`paused` sets the Deployment to 0 replicas and leaves out the autoscaler. /health answers without
calling Cloud SQL, so without this the pods would keep running, and billing, while Cloud SQL is
stopped.
"""
import pulumi
import pulumi_kubernetes as k8s

from config import paused
from gke import k8s_provider
from images import app_image
from k8s_base import app_account, app_env, app_secrets, namespace

LABELS = {"app": "app"}   # the NetworkPolicy of step 6 admits traffic to these pods by this label
PORT = 8000
# The measured peak is about 1 core and 1.9 GiB. Autopilot bills the requests; limits equal to them
# are what Autopilot would set anyway
RESOURCES = {"cpu": "1", "memory": "3Gi"}
HEALTH = {"http_get": {"path": "/health", "port": PORT}}

app_deployment = k8s.apps.v1.Deployment(
    "app-deployment",
    metadata={"name": "app", "namespace": namespace.metadata.name, "labels": LABELS},
    spec={
        # 0 while paused; otherwise unset, so the autoscaler sets it and Pulumi doesn't reset it
        **({"replicas": 0} if paused else {}),
        "selector": {"match_labels": LABELS},
        "template": {
            "metadata": {"labels": LABELS},
            "spec": {
                "service_account_name": app_account.metadata.name,
                "containers": [{
                    "name": "app",
                    "image": app_image.ref,   # by digest, so a new image rolls out
                    "ports": [{"name": "http", "container_port": PORT}],
                    "env_from": [
                        {"config_map_ref": {"name": app_env.metadata.name}},
                        {"secret_ref": {"name": app_secrets.metadata.name}},
                    ],
                    "resources": {"requests": RESOURCES, "limits": RESOURCES},
                    # 24 tries, 5 s apart: the app loads the embedding model before it answers
                    "startup_probe": {**HEALTH, "period_seconds": 5, "failure_threshold": 24},
                    "readiness_probe": {**HEALTH, "period_seconds": 10},
                }],
            },
        },
    },
    # Pulumi waits until the pods are ready; the first may wait a few minutes for a new node
    opts=pulumi.ResourceOptions(provider=k8s_provider,
                                custom_timeouts=pulumi.CustomTimeouts(create="15m", update="15m")),
)

app_service = k8s.core.v1.Service(
    "app-service",
    metadata={
        "name": "app",
        "namespace": namespace.metadata.name,
        # Pulumi would wait for a ready pod behind it, which never comes while paused; the
        # Deployment already waits for ready pods
        "annotations": {"pulumi.com/skipAwait": "true"},
    },
    spec={
        "type": "ClusterIP",   # inside the cluster only; the public entry is frontend's Ingress
        "selector": LABELS,
        "ports": [{"name": "http", "port": PORT, "target_port": PORT}],
    },
    opts=pulumi.ResourceOptions(provider=k8s_provider),
)

# Adds a pod when the pods' average CPU passes 60% of their request, up to 4, and removes pods about
# five minutes after it falls
if not paused:
    k8s.autoscaling.v2.HorizontalPodAutoscaler(
        "app-autoscaler",
        metadata={"name": "app", "namespace": namespace.metadata.name},
        spec={
            "scale_target_ref": {"api_version": "apps/v1", "kind": "Deployment", "name": app_deployment.metadata.name},
            "min_replicas": 1,
            "max_replicas": 4,
            "metrics": [{"type": "Resource", "resource": {
                "name": "cpu", "target": {"type": "Utilization", "average_utilization": 60}}}],
        },
        opts=pulumi.ResourceOptions(provider=k8s_provider),
    )
