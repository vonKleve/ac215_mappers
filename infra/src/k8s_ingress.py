"""The cluster's public entry: an HTTPS load balancer in front of frontend at the static IP from
gke.py, with a Google-managed certificate, and the NetworkPolicy that keeps app private.

The hostname is the static IP with dashes plus .sslip.io, as in 34-8-135-31.sslip.io for
34.8.135.31: sslip.io's DNS answers with the IP written in the name, so there is no domain to buy and
no DNS to set up. The certificate becomes Active up to an hour after the first deploy. Plain HTTP
answers with a redirect to HTTPS, so passwords never travel unencrypted.

`paused` leaves out the Ingress, which deletes the load balancer (about $0.60 a day). The static IP,
the certificate and the redirect setting stay, so a resume serves the same address.
"""
import pulumi
import pulumi_kubernetes as k8s

from config import paused
from gke import frontend_ip, k8s_provider
from k8s_app import LABELS as APP_LABELS
from k8s_app import PORT as APP_PORT
from k8s_base import namespace
from k8s_frontend import LABELS as FRONTEND_LABELS
from k8s_frontend import frontend_service

in_cluster = pulumi.ResourceOptions(provider=k8s_provider)
hostname = frontend_ip.address.apply(lambda ip: ip.replace(".", "-") + ".sslip.io")
CERTIFICATE, FRONTEND_CONFIG = "frontend-cert", "frontend"

certificate = k8s.apiextensions.CustomResource(
    "frontend-certificate",
    api_version="networking.gke.io/v1",
    kind="ManagedCertificate",
    metadata={"name": CERTIFICATE, "namespace": namespace.metadata.name},
    spec={"domains": [hostname]},
    opts=in_cluster,
)

# Settings of the load balancer's front end that an Ingress can't express
frontend_config = k8s.apiextensions.CustomResource(
    "frontend-config",
    api_version="networking.gke.io/v1beta1",
    kind="FrontendConfig",
    metadata={"name": FRONTEND_CONFIG, "namespace": namespace.metadata.name},
    spec={"redirectToHttps": {"enabled": True}},   # 301 from HTTP to HTTPS
    opts=in_cluster,
)

if not paused:
    k8s.networking.v1.Ingress(
        "frontend-ingress",
        metadata={
            "name": "frontend",
            "namespace": namespace.metadata.name,
            "annotations": {
                "kubernetes.io/ingress.class": "gce",   # GKE's external Application Load Balancer
                "kubernetes.io/ingress.global-static-ip-name": frontend_ip.name,
                "networking.gke.io/managed-certificates": CERTIFICATE,
                "networking.gke.io/v1beta1.FrontendConfig": FRONTEND_CONFIG,
            },
        },
        spec={"default_backend": {"service": {"name": frontend_service.metadata.name, "port": {"number": 80}}}},
        # Pulumi waits until the load balancer has its address, about 5 to 10 minutes
        opts=pulumi.ResourceOptions(provider=k8s_provider, depends_on=[certificate, frontend_config],
                                    custom_timeouts=pulumi.CustomTimeouts(create="20m", update="20m")),
    )

# app accepts connections only from frontend's pods, and from a load generator labelled
# role=loadtest (the scaling demo in the Kubernetes runbook). Other pods in the cluster can't call
# it, and nothing outside the cluster reaches the Service anyway. Dataplane V2 enforces it
k8s.networking.v1.NetworkPolicy(
    "app-network-policy",
    metadata={"name": "app-from-frontend", "namespace": namespace.metadata.name},
    spec={
        "pod_selector": {"match_labels": APP_LABELS},
        "policy_types": ["Ingress"],
        "ingress": [{
            "from": [{"pod_selector": {"match_labels": FRONTEND_LABELS}},
                     {"pod_selector": {"match_labels": {"role": "loadtest"}}}],
            "ports": [{"protocol": "TCP", "port": APP_PORT}],
        }],
    },
    opts=in_cluster,
)
