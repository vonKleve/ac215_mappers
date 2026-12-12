"""Who may deploy from GitHub Actions (github_deploy.py), and what CD reads from the stack."""
import sys

import pytest

DEPLOYER = "serviceAccount:map-deployer@test-project.iam.gserviceaccount.com"


def test_only_cd_yml_on_master_of_this_repository_gets_a_token(deploy) -> None:
    provider = deploy()["github-provider"]

    assert provider["oidc"]["issuerUri"] == "https://token.actions.githubusercontent.com"
    condition = provider["attributeCondition"]
    assert "assertion.repository_id == '1378504992'" in condition
    assert "assertion.workflow_ref == 'vonKleve/ac215_mappers/.github/workflows/cd.yml@refs/heads/master'" in condition
    assert "assertion.ref == 'refs/heads/master'" in condition
    assert condition.count("&&") == 2   # all three must hold
    assert provider["attributeMapping"]["attribute.repository_id"] == "assertion.repository_id"


def test_only_the_providers_tokens_may_act_as_map_deployer(deploy) -> None:
    resources = deploy()

    binding = resources["github-acts-as-deployer"]
    assert binding["role"] == "roles/iam.workloadIdentityUser"
    assert binding["member"] == ("principalSet://iam.googleapis.com/projects/123/locations/global/"
                                 "workloadIdentityPools/github/attribute.repository_id/1378504992")
    deployer = resources["map-deployer"]
    assert deployer["accountId"] == "map-deployer"
    acting = [name for name, inputs in resources.items()
              if inputs.get("role") in ("roles/iam.workloadIdentityUser", "roles/iam.serviceAccountTokenCreator")
              and "map-deployer" in str(inputs.get("serviceAccountId", ""))]
    assert acting == ["github-acts-as-deployer"]


def test_map_deployer_has_exactly_the_listed_roles(deploy) -> None:
    resources = deploy()

    granted = {inputs["role"] for inputs in resources.values()
               if inputs.get("member") == DEPLOYER and "project" in inputs}
    assert granted == set(sys.modules["github_deploy"].DEPLOY_ROLES)
    assert not granted & {"roles/owner", "roles/editor"}
    assert len(granted) == 14


def test_map_deployer_may_use_the_state_key(deploy) -> None:
    grant = deploy()["deployer-uses-state-key"]

    assert grant["cryptoKeyId"] == "projects/test-project/locations/us-east1/keyRings/pulumi/cryptoKeys/state"
    assert grant["role"] == "roles/cloudkms.cryptoKeyEncrypterDecrypter"
    assert grant["member"] == DEPLOYER


def test_the_sign_in_apis_are_enabled(deploy) -> None:
    resources = deploy()

    assert resources["sts"]["service"] == "sts.googleapis.com"
    assert resources["iamcredentials"]["service"] == "iamcredentials.googleapis.com"


@pytest.mark.parametrize("paused", ["false", "true"])
def test_paused_changes_nothing_about_who_may_deploy(deploy, paused: str) -> None:
    resources = deploy(paused=paused)

    assert "github-provider" in resources and "github-acts-as-deployer" in resources


def test_the_commit_is_the_one_cd_names(deploy, monkeypatch) -> None:
    deploy()
    images = sys.modules["images"]

    monkeypatch.setenv("MAP_GIT_COMMIT", "abc1234")
    assert images.git_commit() == "abc1234"
    monkeypatch.delenv("MAP_GIT_COMMIT")
    assert images.git_commit() != "abc1234"   # without it, git's own answer


CI_POOL = ("principalSet://iam.googleapis.com/projects/123/locations/global/"
           "workloadIdentityPools/github-ci/attribute.repository_id/1378504992")
DVC_READER = "serviceAccount:map-dvc-reader@test-project.iam.gserviceaccount.com"


def test_ci_yml_gets_its_read_only_token_from_a_pool_of_its_own(deploy) -> None:
    # map-deployer admits every token of the pool `github` that names this repository, so a
    # provider there for ci.yml would let any pull request deploy
    resources = deploy()

    assert resources["github-ci-pool"]["workloadIdentityPoolId"] == "github-ci"
    assert resources["github-pool"]["workloadIdentityPoolId"] == "github"
    provider = resources["github-ci-provider"]
    assert provider["workloadIdentityPoolId"] == "github-ci"
    condition = provider["attributeCondition"]
    assert "assertion.repository_id == '1378504992'" in condition
    assert "assertion.workflow_ref.startsWith('vonKleve/ac215_mappers/.github/workflows/ci.yml@')" in condition
    assert condition.count("&&") == 1   # both must hold


def test_ci_tokens_may_act_only_as_the_dvc_reader_which_has_no_role_here(deploy) -> None:
    resources = deploy()

    from_ci = [name for name, inputs in resources.items() if "github-ci" in str(inputs.get("member", ""))]
    assert from_ci == ["github-ci-acts-as-dvc-reader"]
    binding = resources["github-ci-acts-as-dvc-reader"]
    assert (binding["role"], binding["member"]) == ("roles/iam.workloadIdentityUser", CI_POOL)
    assert "map-dvc-reader" in binding["serviceAccountId"]
    assert not [name for name, inputs in resources.items() if inputs.get("member") == DVC_READER]


# Google refuses a longer one when it creates the pool or provider, and preview doesn't check it.
# On 12 December, a 35-character name made CD's deploys of #80 fail
@pytest.mark.parametrize("name", ["github-pool", "github-provider", "github-ci-pool", "github-ci-provider"])
def test_pool_and_provider_display_names_fit_googles_limit(deploy, name: str) -> None:
    assert len(deploy()[name]["displayName"]) <= 32
