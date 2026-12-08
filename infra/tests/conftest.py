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
}


class RecordingMocks(pulumi.runtime.Mocks):
    """Answers every resource with its own inputs, and keeps them by resource name."""

    def __init__(self) -> None:
        self.inputs: dict[str, dict] = {}

    def new_resource(self, args: pulumi.runtime.MockResourceArgs) -> tuple[str, dict]:
        self.inputs[args.name] = args.inputs
        computed = COMPUTED.get(args.typ, {})
        if args.typ == "gcp:cloudrunv2/service:Service":
            computed = {"uri": f"https://{args.name}.run.test"}   # each service's own URL
        if args.typ == "gcp:serviceaccount/account:Account":
            email = f"{args.name}@test-project.iam.gserviceaccount.com"
            computed = {"email": email, "member": f"serviceAccount:{email}"}
        return f"{args.name}-id", args.inputs | computed

    def call(self, args: pulumi.runtime.MockCallArgs) -> dict:
        return {"accessToken": "token"}   # gcp.organizations.get_client_config, for the registry login


def run_program(**settings: str) -> dict[str, dict]:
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
        importlib.import_module("cloud_run")   # imports every other module but gke
        importlib.import_module("gke")

    run()
    return mocks.inputs


@pytest.fixture
def deploy() -> Callable[..., dict[str, dict]]:
    return run_program
