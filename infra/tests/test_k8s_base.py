"""The cluster's namespace, Kubernetes accounts, ConfigMap and Secret (k8s_base.py).

Each test runs the whole Pulumi program against mocks (conftest.py) and checks the inputs Pulumi
would send."""
import pytest

SECRET = "4dabf18193072939515e22adb298388d"   # how Pulumi marks a secret value it sends


def unwrap(value):
    """The plain value inside a secret value."""
    return value["value"] if isinstance(value, dict) and SECRET in value else value


IN_NAMESPACE = ("app-k8s-account", "ingestion-k8s-account", "app-env", "app-secrets")


@pytest.mark.parametrize("settings", [{}, {"paused": "true"}])
def test_everything_is_in_the_map_namespace_and_survives_a_pause(deploy, settings: dict) -> None:
    resources = deploy(**settings)

    assert resources["map-namespace"]["metadata"]["name"] == "map"
    for name in IN_NAMESPACE:
        assert resources[name]["metadata"]["namespace"] == "map"


# A resource on the default provider would deploy into whatever cluster kubectl points at
def test_every_kubernetes_resource_deploys_through_the_clusters_provider(deploy) -> None:
    resources = deploy()

    for name in ("map-namespace", *IN_NAMESPACE):
        assert "::map-k8s::" in resources.providers[name], name


@pytest.mark.parametrize("name, google_account", [("app", "map-app"), ("ingestion", "map-ingestion")])
def test_each_kubernetes_account_acts_as_its_google_account(deploy, name: str, google_account: str) -> None:
    resources = deploy()
    email = f"{google_account}@test-project.iam.gserviceaccount.com"
    grant = resources[f"k8s-{name}-workload-identity"]

    assert resources[f"{name}-k8s-account"]["metadata"]["name"] == name
    assert resources[f"{name}-k8s-account"]["metadata"]["annotations"] == {"iam.gke.io/gcp-service-account": email}
    assert grant["serviceAccountId"] == f"projects/test-project/serviceAccounts/{email}"
    assert grant["role"] == "roles/iam.workloadIdentityUser"
    assert grant["member"] == f"serviceAccount:test-project.svc.id.goog[map/{name}]"


def test_the_configmap_has_the_cloud_run_apps_environment_without_secrets(deploy) -> None:
    resources = deploy()
    envs = resources["app"]["template"]["containers"][0]["envs"]

    assert resources["app-env"]["data"] == {e["name"]: e["value"] for e in envs if "value" in e}
    assert all(isinstance(value, str) for value in resources["app-env"]["data"].values())


def test_the_secret_has_the_cloud_run_apps_secrets_with_secret_managers_values(deploy) -> None:
    resources = deploy()
    envs = resources["app"]["template"]["containers"][0]["envs"]
    refs = {e["name"]: e["valueSource"]["secretKeyRef"]["secret"] for e in envs if "valueSource" in e}
    data = unwrap(resources["app-secrets"]["stringData"])   # pulumi-kubernetes makes all of it secret

    assert data.keys() == refs.keys()
    for key, secret_id in refs.items():
        assert unwrap(data[key]) == unwrap(resources[f"{secret_id}-version"]["secretData"]), key


# Changed data replaces a ConfigMap or Secret; under a new name, the Deployment using it rolls out
def test_the_configmap_and_secret_are_named_by_pulumi(deploy) -> None:
    resources = deploy()

    assert "name" not in resources["app-env"]["metadata"]
    assert "name" not in resources["app-secrets"]["metadata"]
