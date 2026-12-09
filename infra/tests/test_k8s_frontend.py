"""frontend on the cluster (k8s_frontend.py) and its public entry (k8s_ingress.py).

Each test runs the whole Pulumi program against mocks (conftest.py) and checks the inputs Pulumi
would send."""
NEW = ("frontend-deployment", "frontend-service", "frontend-disruption-budget", "frontend-backend-config",
       "frontend-certificate", "frontend-config", "frontend-ingress", "app-network-policy")


def container(resources: dict[str, dict]) -> dict:
    return resources["frontend-deployment"]["spec"]["template"]["spec"]["containers"][0]


def test_the_frontend_image_is_built_from_the_frontend_directory(deploy) -> None:
    image = deploy()["frontend-image"]

    assert image["context"]["location"] == "../../frontend"
    assert image["dockerfile"]["location"] == "../../frontend/Dockerfile"
    assert image["platforms"] == ["linux/amd64"]


# The load balancer is the only public entry: no Cloud Run frontend, and no grant to allUsers
def test_nothing_on_google_cloud_is_open_to_allusers(deploy) -> None:
    resources = deploy()

    assert [name for name, inputs in resources.items() if inputs.get("member") == "allUsers"] == []
    assert "frontend" not in resources and "map-frontend" not in resources


def test_frontend_runs_two_pods_of_the_frontend_image(deploy) -> None:
    resources = deploy()
    frontend = container(resources)

    assert resources["frontend-deployment"]["metadata"]["namespace"] == "map"
    assert resources["frontend-deployment"]["spec"]["replicas"] == 2
    assert frontend["image"] == "frontend-image@sha256:0123"
    assert frontend["resources"]["requests"] == frontend["resources"]["limits"] == {"cpu": "250m", "memory": "512Mi"}
    assert frontend["readinessProbe"]["httpGet"] == {"path": "/health", "port": 8080}


# In the cluster, nginx calls the Service app without an identity token, and the load balancer's
# entry in X-Forwarded-For comes after the client's
def test_nginx_calls_the_app_service_and_finds_the_client_ip_behind_the_load_balancer(deploy) -> None:
    env = {e["name"]: e["value"] for e in container(deploy())["env"]}

    assert env == {"API_UPSTREAM": "http://app:8000", "CLIENT_IP_ENTRY": "2"}   # no ID_TOKEN_AUDIENCE


def test_the_frontend_service_takes_port_80_to_nginx_for_the_load_balancer(deploy) -> None:
    resources = deploy()
    service = resources["frontend-service"]

    assert service["spec"]["selector"] == resources["frontend-deployment"]["spec"]["template"]["metadata"]["labels"]
    assert service["spec"]["ports"] == [{"name": "http", "port": 80, "targetPort": 8080}]
    assert service["metadata"]["annotations"]["cloud.google.com/neg"] == '{"ingress": true}'


# Autopilot moves pods between nodes; one of the two keeps serving meanwhile
def test_at_most_one_frontend_pod_is_evicted_at_a_time(deploy) -> None:
    resources = deploy()
    budget = resources["frontend-disruption-budget"]["spec"]

    assert budget["minAvailable"] == 1
    assert budget["selector"]["matchLabels"] == resources["frontend-deployment"]["spec"]["template"]["metadata"]["labels"]


def test_the_load_balancer_checks_nginx_health_not_the_page(deploy) -> None:
    resources = deploy()
    annotations = resources["frontend-service"]["metadata"]["annotations"]

    assert annotations["cloud.google.com/backend-config"] == '{"default": "frontend"}'
    assert resources["frontend-backend-config"]["metadata"]["name"] == "frontend"
    assert resources["frontend-backend-config"]["spec"] == {"healthCheck": {"type": "HTTP", "requestPath": "/health",
                                                                            "port": 8080}}


def test_the_ingress_serves_https_at_the_static_ip_with_an_sslip_io_certificate(deploy) -> None:
    resources = deploy()
    annotations = resources["frontend-ingress"]["metadata"]["annotations"]

    assert annotations["kubernetes.io/ingress.global-static-ip-name"] == "map-frontend-ip"
    assert annotations["networking.gke.io/managed-certificates"] == resources["frontend-certificate"]["metadata"]["name"]
    assert resources["frontend-certificate"]["spec"] == {"domains": ["203-0-113-20.sslip.io"]}
    assert resources["frontend-ingress"]["spec"]["defaultBackend"]["service"] == {"name": "frontend",
                                                                                 "port": {"number": 80}}


def test_plain_http_redirects_to_https(deploy) -> None:
    resources = deploy()
    annotations = resources["frontend-ingress"]["metadata"]["annotations"]

    assert annotations["networking.gke.io/v1beta1.FrontendConfig"] == resources["frontend-config"]["metadata"]["name"]
    assert resources["frontend-config"]["spec"] == {"redirectToHttps": {"enabled": True}}


def test_only_frontend_and_the_load_generator_may_call_app(deploy) -> None:
    resources = deploy()
    spec = resources["app-network-policy"]["spec"]

    assert spec["podSelector"]["matchLabels"] == resources["app-deployment"]["spec"]["template"]["metadata"]["labels"]
    assert spec["policyTypes"] == ["Ingress"]
    assert spec["ingress"] == [{
        "from": [{"podSelector": {"matchLabels": {"app": "frontend"}}},
                 {"podSelector": {"matchLabels": {"role": "loadtest"}}}],
        "ports": [{"protocol": "TCP", "port": 8000}],
    }]


def test_a_pause_stops_frontend_and_the_load_balancer_but_keeps_the_address(deploy) -> None:
    resources = deploy(paused="true")

    assert resources["frontend-deployment"]["spec"]["replicas"] == 0
    assert "frontend-ingress" not in resources
    for kept in ("frontend-certificate", "frontend-config", "frontend-backend-config", "map-frontend-ip",
                 "app-network-policy"):
        assert kept in resources


def test_every_new_resource_deploys_through_the_clusters_provider(deploy) -> None:
    resources = deploy()

    for name in NEW:
        assert "::map-k8s::" in resources.providers[name], name
