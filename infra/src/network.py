"""The VPC: one subnet for the HAPI VM, Cloud Run's outgoing traffic and the GKE cluster's pods
and Services, peering for Cloud SQL, and the firewall rules."""
import pulumi_gcp as gcp

from apis import after_apis
from config import region

# network tag of HAPI VM
HAPI_TAG = "hapi"
# take IPs form this range
SUBNET_RANGE = "10.10.0.0/24"
# The GKE cluster's pods and Services (gke.py) take their IPs from these secondary ranges. Both are
# clear of the subnet, of Cloud SQL's peering range (10.237.0.0/16, picked by Google) and of the
# default network's 10.128.0.0/9
POD_RANGE_NAME, POD_RANGE = "pods", "10.20.0.0/17"
SERVICE_RANGE_NAME, SERVICE_RANGE = "services", "10.20.128.0/20"
# ssh through IAP through here
IAP_RANGE = "35.235.240.0/20"

network = gcp.compute.Network("map-vpc", auto_create_subnetworks=False, opts=after_apis)
subnet = gcp.compute.Subnetwork(
    "map-subnet", network=network.id, region=region, ip_cidr_range=SUBNET_RANGE,
    private_ip_google_access=True, # VM reaches Google APIs without public IP
    secondary_ip_ranges=[
        gcp.compute.SubnetworkSecondaryIpRangeArgs(range_name=POD_RANGE_NAME, ip_cidr_range=POD_RANGE),
        gcp.compute.SubnetworkSecondaryIpRangeArgs(range_name=SERVICE_RANGE_NAME, ip_cidr_range=SERVICE_RANGE),
    ],
)

# Private services access: Cloud SQL needs peering (psa) since it runs in a network of it's own (GCP 'particularity')
psa_range = gcp.compute.GlobalAddress(
    "map-psa-range", network=network.id, purpose="VPC_PEERING", address_type="INTERNAL",
    prefix_length=16, opts=after_apis
)
psa = gcp.servicenetworking.Connection(
    "map-psa", network=network.id, service="servicenetworking.googleapis.com",
    reserved_peering_ranges=[psa_range.name],
    deletion_policy="ABANDON" # otherwise `pulumi destroy` will fail since Cloud SQL still uses it
)

# Cloud Run's Direct VPC egress takes its IPs from the subnet's main range, so this rule admits app and
# the job; the cluster's pods connect from the pod range
gcp.compute.Firewall(
    "allow-hapi-from-subnet", network=network.id, source_ranges=[SUBNET_RANGE, POD_RANGE],
    target_tags=[HAPI_TAG], allows=[gcp.compute.FirewallAllowArgs(protocol="tcp", ports=["8080"])]
)
gcp.compute.Firewall(
    "allow-ssh-from-iap", network=network.id, source_ranges=[IAP_RANGE],
    target_tags=[HAPI_TAG], allows=[gcp.compute.FirewallAllowArgs(protocol="tcp", ports=["22"])]
)
