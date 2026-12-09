"""The GKE Autopilot cluster `map`, the static IP its Ingress will use, and the Kubernetes provider
that the cluster's resources deploy through.

Autopilot: Google runs and patches the nodes and bills each pod's requested CPU and memory, and
Workload Identity is on. The cluster sits in map-vpc, so pods reach Cloud SQL and the HAPI VM by
private IP; its pods and Services take their IPs from the subnet's secondary ranges (network.py).
"""
import pulumi
import pulumi_gcp as gcp
import pulumi_kubernetes as k8s
import yaml

from apis import after_apis
from config import project, protect, region
from network import POD_RANGE_NAME, SERVICE_RANGE_NAME, network, subnet
from storage import image_registry

cluster = gcp.container.Cluster(
    "map-gke",
    name="map",
    location=region,   # regional: the only kind Autopilot makes
    enable_autopilot=True,
    network=network.id,
    subnetwork=subnet.id,
    ip_allocation_policy=gcp.container.ClusterIpAllocationPolicyArgs(
        cluster_secondary_range_name=POD_RANGE_NAME,
        services_secondary_range_name=SERVICE_RANGE_NAME,
    ),
    deletion_protection=protect,   # a teardown sets protect to false first (docs/runbooks/cloud.md)
    opts=after_apis,
)

# Autopilot's nodes run as the default Compute Engine account. These two grants let it pull the
# images and write the nodes' logs and metrics, so it no longer depends on the Editor role that
# Google gives it, and that role can be removed (docs/runbooks/cloud-cleanup.md)
node_account = gcp.compute.get_default_service_account_output(project=project)
gcp.projects.IAMMember(
    "gke-nodes-default-role", project=project, role="roles/container.defaultNodeServiceAccount",
    member=node_account.member, opts=after_apis,
)
gcp.artifactregistry.RepositoryIamMember(
    "gke-nodes-pull-images", repository=image_registry.name, location=region,
    role="roles/artifactregistry.reader", member=node_account.member,
)

# The public address of the frontend's Ingress, reserved before the Ingress exists, so the hostname
# and the QR code never change. It stays while the stack is paused
frontend_ip = gcp.compute.GlobalAddress("map-frontend-ip", name="map-frontend-ip", opts=after_apis)


def kubeconfig(endpoint: str, ca_certificate: str) -> str:
    """A kubeconfig that signs in through gke-gcloud-auth-plugin, as kubectl does after
    `gcloud container clusters get-credentials`. It holds no secret: the plugin fetches a token from
    the caller's gcloud credentials at each call."""
    return yaml.safe_dump({
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [{"name": "map", "cluster": {"server": f"https://{endpoint}",
                                                 "certificate-authority-data": ca_certificate}}],
        "contexts": [{"name": "map", "context": {"cluster": "map", "user": "map"}}],
        "current-context": "map",
        "users": [{"name": "map", "user": {"exec": {
            "apiVersion": "client.authentication.k8s.io/v1beta1",
            "command": "gke-gcloud-auth-plugin",
            "installHint": "gcloud components install gke-gcloud-auth-plugin",
            "provideClusterInfo": True,
        }}}],
    })


k8s_provider = k8s.Provider(
    "map-k8s",
    kubeconfig=pulumi.Output.all(cluster.endpoint, cluster.master_auth.cluster_ca_certificate).apply(
        lambda args: kubeconfig(*args)),
)
