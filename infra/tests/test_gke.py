"""The GKE cluster, its address ranges, HAPI's firewall for its pods, the frontend's static IP and the
Kubernetes provider (gke.py, network.py).

Each test runs the whole Pulumi program against mocks (conftest.py) and checks the inputs Pulumi
would send."""
import ipaddress

import pytest
import yaml


def test_the_cluster_is_autopilot_in_map_vpc(deploy) -> None:
    resources = deploy()
    cluster = resources["map-gke"]

    assert cluster["name"] == "map"
    assert cluster["enableAutopilot"] is True
    assert cluster["location"] == "us-east1"
    assert cluster["network"] == "map-vpc-id"
    assert cluster["subnetwork"] == "map-subnet-id"
    assert resources["container"]["service"] == "container.googleapis.com"


def test_the_cluster_uses_the_subnets_secondary_ranges(deploy) -> None:
    resources = deploy()
    ranges = {r["rangeName"]: r["ipCidrRange"] for r in resources["map-subnet"]["secondaryIpRanges"]}
    policy = resources["map-gke"]["ipAllocationPolicy"]

    assert ranges[policy["clusterSecondaryRangeName"]] == "10.20.0.0/17"
    assert ranges[policy["servicesSecondaryRangeName"]] == "10.20.128.0/20"


def test_the_cluster_ranges_overlap_nothing_in_use(deploy) -> None:
    subnet = deploy()["map-subnet"]
    pods, services = (ipaddress.ip_network(r["ipCidrRange"]) for r in subnet["secondaryIpRanges"])
    in_use = [ipaddress.ip_network(subnet["ipCidrRange"]),
              ipaddress.ip_network("10.237.0.0/16"),   # Cloud SQL's peering range, picked by Google
              ipaddress.ip_network("10.128.0.0/9")]    # the default network's subnets

    assert not pods.overlaps(services)
    for taken in in_use:
        assert not pods.overlaps(taken), f"{pods} overlaps {taken}"
        assert not services.overlaps(taken), f"{services} overlaps {taken}"


@pytest.mark.parametrize("settings", [{}, {"paused": "true"}])
def test_the_frontend_ip_is_global_and_survives_a_pause(deploy, settings: dict) -> None:
    resources = deploy(**settings)

    assert resources["map-frontend-ip"]["name"] == "map-frontend-ip"
    assert "region" not in resources["map-frontend-ip"]   # global, as an Ingress needs


def test_the_cluster_is_protected_until_a_teardown(deploy) -> None:
    assert deploy()["map-gke"]["deletionProtection"] is True
    assert deploy(protect="false")["map-gke"]["deletionProtection"] is False


def test_the_kubernetes_provider_signs_in_through_the_gke_plugin(deploy) -> None:
    config = yaml.safe_load(deploy()["map-k8s"]["kubeconfig"])

    assert config["clusters"][0]["cluster"]["server"] == "https://203.0.113.10"
    assert config["clusters"][0]["cluster"]["certificate-authority-data"] == "Y2EtY2VydA=="
    assert config["users"][0]["user"]["exec"]["command"] == "gke-gcloud-auth-plugin"


# Pods connect from the pod range, not from the subnet's main range, so without it HAPI times out
def test_hapi_admits_the_subnet_and_the_pods_on_8080_only(deploy) -> None:
    rule = deploy()["allow-hapi-from-subnet"]

    assert rule["sourceRanges"] == ["10.10.0.0/24", "10.20.0.0/17"]
    assert rule["targetTags"] == ["hapi"]
    assert rule["allows"] == [{"protocol": "tcp", "ports": ["8080"]}]
