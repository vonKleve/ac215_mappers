"""The ingestion job's template on the cluster (k8s_ingestion.py).

Each test runs the whole Pulumi program against mocks (conftest.py) and checks the inputs Pulumi
would send."""
import pytest


def job(resources: dict[str, dict]) -> dict:
    return resources["ingestion-cronjob"]["spec"]["jobTemplate"]["spec"]


def pod(resources: dict[str, dict]) -> dict:
    return job(resources)["template"]["spec"]


def cloud_run_container(resources: dict[str, dict]) -> dict:
    return resources["ingestion"]["template"]["template"]["containers"][0]


# A pause doesn't touch it: a suspended CronJob runs nothing and costs nothing
@pytest.mark.parametrize("settings", [{}, {"paused": "true"}])
def test_the_cronjob_never_runs_by_itself(deploy, settings: dict) -> None:
    resources = deploy(**settings)
    cronjob = resources["ingestion-cronjob"]

    assert cronjob["metadata"] == {"name": "ingestion", "namespace": "map"}
    assert cronjob["spec"]["suspend"] is True
    assert "::map-k8s::" in resources.providers["ingestion-cronjob"]


def test_a_run_does_what_the_cloud_run_job_does(deploy) -> None:
    resources = deploy()
    container, cloud_run = pod(resources)["containers"][0], cloud_run_container(resources)

    assert pod(resources)["serviceAccountName"] == "ingestion"
    assert container["image"] == cloud_run["image"] == "ingestion-image@sha256:0123"
    assert (container["command"], container["args"]) == (cloud_run["commands"], cloud_run["args"])
    assert container["resources"]["requests"] == container["resources"]["limits"] == cloud_run["resources"]["limits"]
    assert job(resources)["activeDeadlineSeconds"] == int(resources["ingestion"]["template"]["template"]["timeout"][:-1])


def test_a_run_has_the_cloud_run_jobs_environment(deploy) -> None:
    resources = deploy()
    env = {e["name"]: e for e in pod(resources)["containers"][0]["env"]}
    cloud_run = {e["name"]: e for e in cloud_run_container(resources)["envs"]}

    assert env.keys() == cloud_run.keys()
    for name, e in cloud_run.items():
        if "value" in e:
            assert env[name]["value"] == e["value"], name
    # the database URL from the app's Secret, which holds the same Secret Manager value
    assert env["DATABASE_URL"]["valueFrom"] == {"secretKeyRef": {"name": "app-secrets-1a2b3c4d", "key": "DATABASE_URL"}}


# Kubernetes retries a failed pod once; Cloud Run doesn't, but a rerun skips what is done
def test_a_failed_pod_is_retried_once_and_never_restarted(deploy) -> None:
    resources = deploy()

    assert job(resources)["backoffLimit"] == 1
    assert pod(resources)["restartPolicy"] == "Never"


def test_the_bundles_bucket_is_mounted_read_only_at_data_raw(deploy) -> None:
    resources = deploy()
    template = job(resources)["template"]
    volume = template["spec"]["volumes"][0]

    assert template["metadata"]["annotations"]["gke-gcsfuse/volumes"] == "true"
    assert volume["csi"]["driver"] == "gcsfuse.csi.storage.gke.io"
    assert volume["csi"]["readOnly"] is True
    assert volume["csi"]["volumeAttributes"]["bucketName"] == "test-project-data-bundles"
    assert "implicit-dirs" in volume["csi"]["volumeAttributes"]["mountOptions"]   # no folder objects
    assert pod(resources)["containers"][0]["volumeMounts"] == [
        {"name": volume["name"], "mountPath": "/app/data/raw", "readOnly": True}]
