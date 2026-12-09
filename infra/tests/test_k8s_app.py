"""app on the cluster: its Deployment, Service and autoscaler (k8s_app.py), and the roles of the
nodes' account (gke.py).

Each test runs the whole Pulumi program against mocks (conftest.py) and checks the inputs Pulumi
would send."""
import pytest

APP = ("app-deployment", "app-service", "app-autoscaler")


def container(resources: dict[str, dict]) -> dict:
    return resources["app-deployment"]["spec"]["template"]["spec"]["containers"][0]


def test_app_runs_the_app_image_as_the_app_account_in_map(deploy) -> None:
    resources = deploy()
    deployment = resources["app-deployment"]

    assert deployment["metadata"]["name"] == "app"
    assert deployment["metadata"]["namespace"] == "map"
    assert deployment["spec"]["template"]["spec"]["serviceAccountName"] == "app"
    assert container(resources)["image"] == "app-image@sha256:0123"   # by digest, like Cloud Run


def test_app_takes_its_environment_from_the_configmap_and_the_secret(deploy) -> None:
    env_from = container(deploy())["envFrom"]

    assert env_from == [{"configMapRef": {"name": "app-env-1a2b3c4d"}},
                        {"secretRef": {"name": "app-secrets-1a2b3c4d"}}]


def test_each_pod_gets_1_vcpu_and_3_gib(deploy) -> None:
    resources = container(deploy())["resources"]

    assert resources["requests"] == {"cpu": "1", "memory": "3Gi"}
    assert resources["limits"] == resources["requests"]


def test_a_pod_has_2_minutes_to_start_and_is_ready_when_health_answers(deploy) -> None:
    app = container(deploy())
    startup = app["startupProbe"]

    assert startup["httpGet"] == {"path": "/health", "port": 8000}
    assert startup["periodSeconds"] * startup["failureThreshold"] == 120
    assert app["readinessProbe"]["httpGet"] == {"path": "/health", "port": 8000}


# frontend's nginx calls http://app:8000, which only resolves inside the cluster
def test_the_service_app_reaches_the_pods_on_8000_inside_the_cluster(deploy) -> None:
    resources = deploy()
    service = resources["app-service"]

    assert service["metadata"]["name"] == "app"
    assert service["spec"]["type"] == "ClusterIP"
    assert service["spec"]["selector"] == resources["app-deployment"]["spec"]["template"]["metadata"]["labels"]
    assert service["spec"]["ports"] == [{"name": "http", "port": 8000, "targetPort": 8000}]


def test_the_autoscaler_keeps_1_to_4_pods_at_60_percent_cpu(deploy) -> None:
    resources = deploy()
    spec = resources["app-autoscaler"]["spec"]

    assert spec["scaleTargetRef"] == {"apiVersion": "apps/v1", "kind": "Deployment", "name": "app"}
    assert (spec["minReplicas"], spec["maxReplicas"]) == (1, 4)
    assert spec["metrics"][0]["resource"] == {"name": "cpu", "target": {"type": "Utilization",
                                                                      "averageUtilization": 60}}
    assert "replicas" not in resources["app-deployment"]["spec"]   # else each pulumi up would undo it


def test_a_pause_stops_the_pods_and_removes_the_autoscaler(deploy) -> None:
    resources = deploy(paused="true")

    assert resources["app-deployment"]["spec"]["replicas"] == 0
    assert "app-autoscaler" not in resources
    assert "app-service" in resources


def test_every_app_resource_deploys_through_the_clusters_provider(deploy) -> None:
    resources = deploy()

    for name in APP:
        assert "::map-k8s::" in resources.providers[name], name


@pytest.mark.parametrize("name, role", [("gke-nodes-default-role", "roles/container.defaultNodeServiceAccount"),
                                        ("gke-nodes-pull-images", "roles/artifactregistry.reader")])
def test_the_nodes_account_has_its_own_roles_besides_editor(deploy, name: str, role: str) -> None:
    grant = deploy()[name]

    assert grant["role"] == role
    assert grant["member"] == "serviceAccount:123-compute@developer.gserviceaccount.com"
