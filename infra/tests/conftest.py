"""Runs the whole Pulumi program against mocks, so nothing reaches Google Cloud, and hands each test
the inputs Pulumi would send, by resource name."""
import asyncio
import importlib
import sys
from collections.abc import Callable
from pathlib import Path

import pulumi
import pytest

SRC = Path(__file__).parent.parent / "src"
sys.path.insert(0, str(SRC))
# The program's modules create their resources when imported, so each run imports them anew
PROGRAM = {path.stem for path in SRC.glob("*.py")} - {"__main__"}


# Outputs that Google Cloud computes and the program joins into strings (the database URL secret)
COMPUTED = {
    "random:index/randomPassword:RandomPassword": {"result": "password"},
    "gcp:sql/databaseInstance:DatabaseInstance": {"privateIpAddress": "10.0.0.3"},
    # the cluster's address and CA certificate, which gke.py joins into the Kubernetes provider's kubeconfig
    "gcp:container/cluster:Cluster": {"endpoint": "203.0.113.10",
                                      "masterAuth": {"clusterCaCertificate": "Y2EtY2VydA=="}},
    # the address of a reserved IP, which k8s_ingress.py writes into the frontend's hostname
    "gcp:compute/globalAddress:GlobalAddress": {"address": "203.0.113.20"},
}


class Resources(dict):
    """Each resource's inputs by name; `providers` has each resource's provider reference by name,
    empty for a resource on its default provider."""

    def __init__(self) -> None:
        super().__init__()
        self.providers: dict[str, str] = {}


class RecordingMocks(pulumi.runtime.Mocks):
    """Answers every resource with its own inputs, and keeps them by resource name."""

    def __init__(self) -> None:
        self.inputs = Resources()

    def new_resource(self, args: pulumi.runtime.MockResourceArgs) -> tuple[str, dict]:
        self.inputs[args.name] = args.inputs
        self.inputs.providers[args.name] = args.provider or ""
        computed = COMPUTED.get(args.typ, {})
        if args.typ == "gcp:cloudrunv2/service:Service":
            computed = {"uri": f"https://{args.name}.run.test"}   # each service's own URL
        if args.typ == "docker-build:index:Image":
            computed = {"ref": f"{args.name}@sha256:0123"}   # each image's own digest
        if args.typ.startswith("kubernetes:") and "name" not in args.inputs.get("metadata", {}):
            # Pulumi names it as it creates it: the resource name and a random suffix
            computed = {"metadata": args.inputs.get("metadata", {}) | {"name": f"{args.name}-1a2b3c4d"}}
        if args.typ == "gcp:iam/workloadIdentityPool:WorkloadIdentityPool":
            # the pool's full name, which github_deploy.py writes into who may act as each account
            computed = {"name": "projects/123/locations/global/workloadIdentityPools/"
                                + args.inputs["workloadIdentityPoolId"]}
        if args.typ == "gcp:serviceaccount/account:Account":
            email = f"{args.name}@test-project.iam.gserviceaccount.com"
            computed = {"email": email, "member": f"serviceAccount:{email}",
                        "name": f"projects/test-project/serviceAccounts/{email}"}
        return f"{args.name}-id", args.inputs | computed

    def call(self, args: pulumi.runtime.MockCallArgs) -> dict:
        if args.token == "gcp:compute/getDefaultServiceAccount:getDefaultServiceAccount":
            email = "123-compute@developer.gserviceaccount.com"   # the GKE nodes' account
            return {"email": email, "member": f"serviceAccount:{email}"}
        return {"accessToken": "token"}   # gcp.organizations.get_client_config, for the registry login


def run_program(**settings: str) -> Resources:
    """Run the program with these stack settings; return each resource's inputs by name."""
    pulumi.runtime.set_all_config({"gcp:project": "test-project", "gcp:region": "us-east1"}
                                  | {f"map-infra:{key}": value for key, value in settings.items()})
    # Python 3.14 makes no event loop by itself, and the Pulumi SDK expects one
    asyncio.set_event_loop(asyncio.new_event_loop())
    mocks = RecordingMocks()
    pulumi.runtime.set_mocks(mocks, project="map-infra", stack="test", preview=False)
    for name in PROGRAM:
        sys.modules.pop(name, None)

    @pulumi.runtime.test
    def run() -> None:
        importlib.import_module("k8s_ingress")     # imports every module but k8s_ingestion
        importlib.import_module("k8s_ingestion")
        importlib.import_module("github_deploy")

    run()
    return mocks.inputs


@pytest.fixture
def deploy() -> Callable[..., Resources]:
    return run_program
