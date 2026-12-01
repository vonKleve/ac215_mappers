"""The config bucket that holds the feature flags file, who may read it, and where the app finds it."""

BUCKET = "test-project-app-config"


def test_the_config_bucket_is_private_and_keeps_old_versions(deploy) -> None:
    bucket = deploy()["app-config"]

    assert bucket["name"] == BUCKET
    assert bucket["versioning"] == {"enabled": True}
    assert bucket["publicAccessPrevention"] == "enforced"
    assert bucket["uniformBucketLevelAccess"] is True


def test_the_app_only_reads_the_config_bucket_and_nobody_else_has_access(deploy) -> None:
    resources = deploy()

    grants = [(name, inputs) for name, inputs in resources.items()
              if inputs.get("bucket") == BUCKET and "role" in inputs]
    assert [name for name, _ in grants] == ["app-reads-feature-flags"]
    assert grants[0][1]["role"] == "roles/storage.objectViewer"   # the member is computed, so the mocks omit it


def test_the_app_gets_the_flags_file_as_a_uri(deploy) -> None:
    envs = deploy()["app"]["template"]["containers"][0]["envs"]

    # Output.concat resolves under the mocks, so the whole URI can be checked
    assert {e["name"]: e.get("value") for e in envs}["FEATURE_FLAGS"] == f"gs://{BUCKET}/flags.json"


def test_other_buckets_keep_no_old_versions(deploy) -> None:
    assert "versioning" not in deploy()["patient-uploads"]
