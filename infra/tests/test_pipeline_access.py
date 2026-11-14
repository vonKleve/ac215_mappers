"""What the evaluation pipeline's service account, map-pipeline, may do, and the image it runs."""


def test_the_pipeline_may_call_app_and_run_the_ingestion_job(deploy) -> None:
    resources = deploy(wandbApiKey="key")

    assert resources["pipeline-calls-app"]["role"] == "roles/run.invoker"
    assert resources["pipeline-calls-app"]["name"] == resources["app"]["name"]
    assert resources["pipeline-runs-ingestion"]["role"] == "roles/run.invoker"
    assert resources["pipeline-runs-ingestion"]["name"] == "ingestion"
    assert resources["pipeline-follows-run-jobs"]["role"] == "roles/run.viewer"
    assert resources["pipeline-signs-id-tokens"]["role"] == "roles/iam.serviceAccountTokenCreator"


def test_the_wandb_key_becomes_a_secret_only_the_pipeline_reads(deploy) -> None:
    resources = deploy(wandbApiKey="key")

    # Pulumi keeps it a secret: the mock receives it wrapped, never as plain text
    assert resources["wandb-api-key-version"]["secretData"]["value"] == "key"
    readers = [name for name, inputs in resources.items()
               if inputs.get("role") == "roles/secretmanager.secretAccessor"
               and inputs.get("secretId") == resources["pipeline-reads-wandb-key"]["secretId"]]
    assert readers == ["pipeline-reads-wandb-key"]


def test_without_a_wandb_key_there_is_no_secret(deploy) -> None:
    resources = deploy()

    assert "wandb-api-key" not in resources
    assert "pipeline-reads-wandb-key" not in resources


def test_the_evaluation_image_is_built_from_its_dockerfile_with_the_commit(deploy) -> None:
    image = deploy()["evaluation-image"]

    assert image["dockerfile"]["location"] == "../../evaluation/Dockerfile"
    assert image["platforms"] == ["linux/amd64"]
    assert "GIT_COMMIT" in image["buildArgs"]
