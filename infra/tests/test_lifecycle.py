"""The stack settings that pause and tear down MAP (config.py: paused, protect).

Each test runs the whole Pulumi program against mocks (conftest.py) and checks the inputs Pulumi
would send for Cloud SQL, the HAPI VM, the buckets and the frontend's public access."""
import pytest


def test_a_new_stack_runs_and_is_protected(deploy) -> None:
    resources = deploy()

    assert resources["map-db"]["settings"]["activationPolicy"] == "ALWAYS"
    assert resources["hapi"]["desiredStatus"] == "RUNNING"
    assert resources["map-db"]["deletionProtection"] is True
    assert resources["map-db"]["settings"]["deletionProtectionEnabled"] is True
    assert resources["data-bundles"]["forceDestroy"] is False
    assert resources["pipeline-artifacts"]["forceDestroy"] is False


def test_paused_stops_cloud_sql_and_the_vm_and_keeps_protection(deploy) -> None:
    resources = deploy(paused="true")

    assert resources["map-db"]["settings"]["activationPolicy"] == "NEVER"
    assert resources["hapi"]["desiredStatus"] == "TERMINATED"
    assert resources["map-db"]["deletionProtection"] is True
    assert resources["data-bundles"]["forceDestroy"] is False


def test_paused_keeps_the_app_service(deploy) -> None:
    running, paused = deploy(), deploy(paused="true")

    assert paused["app"] == running["app"]


def test_paused_takes_the_frontend_offline_and_keeps_its_service(deploy) -> None:
    running, paused = deploy(), deploy(paused="true")

    assert running["frontend-public"]["member"] == "allUsers"
    assert "frontend-public" not in paused   # visitors get Google's 403 page
    assert paused["frontend"] == running["frontend"]   # same service, so the same URL on resume


@pytest.mark.parametrize("value", ["false", "False"])
def test_protect_false_lets_destroy_delete_cloud_sql_and_the_buckets(deploy, value: str) -> None:
    resources = deploy(protect=value)

    assert resources["map-db"]["deletionProtection"] is False
    assert resources["map-db"]["settings"]["deletionProtectionEnabled"] is False
    assert resources["data-bundles"]["forceDestroy"] is True
    assert resources["pipeline-artifacts"]["forceDestroy"] is True
    # a teardown doesn't stop anything by itself
    assert resources["map-db"]["settings"]["activationPolicy"] == "ALWAYS"
