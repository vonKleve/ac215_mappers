"""The stack settings that pause and tear down MAP (config.py: paused, protect).

Each test runs the whole Pulumi program against mocks, so nothing reaches Google Cloud, and checks
the inputs Pulumi would send for Cloud SQL, the HAPI VM and the buckets."""
import asyncio
import importlib
import sys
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
}


class RecordingMocks(pulumi.runtime.Mocks):
    """Answers every resource with its own inputs, and keeps them by resource name."""

    def __init__(self) -> None:
        self.inputs: dict[str, dict] = {}

    def new_resource(self, args: pulumi.runtime.MockResourceArgs) -> tuple[str, dict]:
        self.inputs[args.name] = args.inputs
        return f"{args.name}-id", args.inputs | COMPUTED.get(args.typ, {})

    def call(self, args: pulumi.runtime.MockCallArgs) -> dict:
        return {"accessToken": "token"}   # gcp.organizations.get_client_config, for the registry login


def deploy(**settings: str) -> dict[str, dict]:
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
        importlib.import_module("cloud_run")   # imports every other module

    run()
    return mocks.inputs


def test_a_new_stack_runs_and_is_protected() -> None:
    resources = deploy()

    assert resources["map-db"]["settings"]["activationPolicy"] == "ALWAYS"
    assert resources["hapi"]["desiredStatus"] == "RUNNING"
    assert resources["map-db"]["deletionProtection"] is True
    assert resources["map-db"]["settings"]["deletionProtectionEnabled"] is True
    assert resources["data-bundles"]["forceDestroy"] is False
    assert resources["pipeline-artifacts"]["forceDestroy"] is False


def test_paused_stops_cloud_sql_and_the_vm_and_keeps_protection() -> None:
    resources = deploy(paused="true")

    assert resources["map-db"]["settings"]["activationPolicy"] == "NEVER"
    assert resources["hapi"]["desiredStatus"] == "TERMINATED"
    assert resources["map-db"]["deletionProtection"] is True
    assert resources["data-bundles"]["forceDestroy"] is False


def test_paused_keeps_the_app_service() -> None:
    running, paused = deploy(), deploy(paused="true")

    assert paused["app"] == running["app"]


@pytest.mark.parametrize("value", ["false", "False"])
def test_protect_false_lets_destroy_delete_cloud_sql_and_the_buckets(value: str) -> None:
    resources = deploy(protect=value)

    assert resources["map-db"]["deletionProtection"] is False
    assert resources["map-db"]["settings"]["deletionProtectionEnabled"] is False
    assert resources["data-bundles"]["forceDestroy"] is True
    assert resources["pipeline-artifacts"]["forceDestroy"] is True
    # a teardown doesn't stop anything by itself
    assert resources["map-db"]["settings"]["activationPolicy"] == "ALWAYS"
