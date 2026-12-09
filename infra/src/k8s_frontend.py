"""frontend on the cluster: a Deployment of nginx with the React app, and the Service `frontend` that
the Ingress (k8s_ingress.py) sends visitors to.

It runs the same image as the Cloud Run frontend service. nginx forwards the UI's API routes to the
Service `app` (k8s_app.py) inside the cluster, so it sends no identity token: ID_TOKEN_AUDIENCE stays
unset. `paused` sets it to 0 replicas, like app.
"""
import pulumi
import pulumi_kubernetes as k8s

from config import paused
from gke import k8s_provider
from images import frontend_image
from k8s_app import PORT as APP_PORT
from k8s_app import app_service
from k8s_base import namespace

LABELS = {"app": "frontend"}   # the NetworkPolicy (k8s_ingress.py) lets these pods call app
PORT = 8080                    # nginx-unprivileged can't listen on 80
# Autopilot's smallest pod
RESOURCES = {"cpu": "250m", "memory": "512Mi"}

frontend_deployment = k8s.apps.v1.Deployment(
    "frontend-deployment",
    metadata={"name": "frontend", "namespace": namespace.metadata.name, "labels": LABELS},
    spec={
        # two, so a visitor never waits for a restarting pod
        "replicas": 0 if paused else 2,
        "selector": {"match_labels": LABELS},
        "template": {
            "metadata": {"labels": LABELS},
            "spec": {
                "containers": [{
                    "name": "frontend",
                    "image": frontend_image.ref,   # by digest, so a new image rolls out
                    "ports": [{"name": "http", "container_port": PORT}],
                    "env": [
                        # nginx resolves the name once, as it starts, so the Service must exist first
                        {"name": "API_UPSTREAM", "value": f"http://app:{APP_PORT}"},
                        # the load balancer appends the client's IP and then its own address to
                        # X-Forwarded-For; nginx limits requests per client IP
                        {"name": "CLIENT_IP_ENTRY", "value": "2"},
                    ],
                    "resources": {"requests": RESOURCES, "limits": RESOURCES},
                    # the load balancer's health check uses this path too
                    "readiness_probe": {"http_get": {"path": "/health", "port": PORT}, "period_seconds": 10},
                }],
            },
        },
    },
    opts=pulumi.ResourceOptions(provider=k8s_provider, depends_on=[app_service]),
)

frontend_service = k8s.core.v1.Service(
    "frontend-service",
    metadata={
        "name": "frontend",
        "namespace": namespace.metadata.name,
        "annotations": {
            "pulumi.com/skipAwait": "true",   # see app_service in k8s_app.py
            # the load balancer sends requests straight to the pods' IPs (container-native load balancing)
            "cloud.google.com/neg": '{"ingress": true}',
        },
    },
    spec={
        "type": "ClusterIP",
        "selector": LABELS,
        "ports": [{"name": "http", "port": 80, "target_port": PORT}],
    },
    opts=pulumi.ResourceOptions(provider=k8s_provider),
)
