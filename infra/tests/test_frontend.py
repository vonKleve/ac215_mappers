"""The frontend service: public, calling app with its own identity, and granted nothing else."""

FRONTEND_MEMBER = "serviceAccount:map-frontend@test-project.iam.gserviceaccount.com"


def grants_to(resources: dict[str, dict], member: str) -> dict[str, dict]:
    """Every IAM grant whose member is this one, by name."""
    return {name: inputs for name, inputs in resources.items() if inputs.get("member") == member}


def test_the_frontend_service_points_at_the_app_url(deploy) -> None:
    resources = deploy()
    container = resources["frontend"]["template"]["containers"][0]
    envs = {e["name"]: e["value"] for e in container["envs"]}

    assert resources["frontend"]["name"] == "frontend"
    assert container["ports"]["containerPort"] == 8080
    assert envs == {"API_UPSTREAM": "https://app.run.test", "ID_TOKEN_AUDIENCE": "https://app.run.test"}


def test_the_frontend_runs_as_map_frontend_without_vpc_access(deploy) -> None:
    resources = deploy()
    template = resources["frontend"]["template"]

    assert resources["map-frontend"]["accountId"] == "map-frontend"
    assert template["serviceAccount"] == "map-frontend@test-project.iam.gserviceaccount.com"
    assert "vpcAccess" not in template
    assert template["containers"][0]["startupProbe"]["httpGet"] == {"path": "/health", "port": 8080}


def test_the_frontend_image_is_built_from_the_frontend_directory(deploy) -> None:
    image = deploy()["frontend-image"]

    assert image["context"]["location"] == "../../frontend"
    assert image["dockerfile"]["location"] == "../../frontend/Dockerfile"
    assert image["platforms"] == ["linux/amd64"]


def test_allusers_invokes_the_frontend_and_nothing_else(deploy) -> None:
    public = grants_to(deploy(), "allUsers")

    assert list(public) == ["frontend-public"]
    assert public["frontend-public"]["role"] == "roles/run.invoker"
    assert public["frontend-public"]["name"] == "frontend"


def test_the_frontend_account_invokes_app_and_has_no_other_grant(deploy) -> None:
    resources = deploy()
    grants = grants_to(resources, FRONTEND_MEMBER)

    assert list(grants) == ["frontend-calls-app"]
    assert grants["frontend-calls-app"]["role"] == "roles/run.invoker"
    assert grants["frontend-calls-app"]["name"] == resources["app"]["name"]
