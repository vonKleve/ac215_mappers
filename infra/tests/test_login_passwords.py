"""The login passwords: two secrets, who reads them, and how the app gets them."""

PASSWORDS = ("admin-password", "demo-patient-password")


def readers(resources: dict[str, dict], secret: str) -> list[str]:
    """The grants on this secret, by name (the member is computed, so the mocks omit it)."""
    return sorted(name for name, inputs in resources.items()   # sorted: resources register in varying order
                  if inputs.get("secretId") == f"{secret}-id" and "role" in inputs)


def test_both_passwords_are_secrets(deploy) -> None:
    resources = deploy()

    for name in PASSWORDS:
        assert resources[name]["secretId"] == name
        assert f"{name}-version" in resources


# The pipeline reads both: Tier 1 logs in as the admin, Tier 2 as each demo patient. The demo
# password adds no access, because the admin password already logs in as any patient.
def test_the_app_and_the_pipeline_read_both_passwords(deploy) -> None:
    resources = deploy()

    assert readers(resources, "admin-password") == ["app-reads-admin-password", "pipeline-reads-admin-password"]
    assert readers(resources, "demo-patient-password") == ["app-reads-demo-patient-password",
                                                           "pipeline-reads-demo-patient-password"]


def test_the_apps_environment_refers_to_both_secrets(deploy) -> None:
    envs = deploy()["app"]["template"]["containers"][0]["envs"]
    refs = {e["name"]: e["valueSource"]["secretKeyRef"] for e in envs if "valueSource" in e}

    assert refs["ADMIN_PASSWORD"] == {"secret": "admin-password", "version": "latest"}
    assert refs["DEMO_PATIENT_PASSWORD"] == {"secret": "demo-patient-password", "version": "latest"}


def test_unset_passwords_are_generated_with_24_characters(deploy) -> None:
    resources = deploy()

    for name in PASSWORDS:
        assert resources[f"{name}-generated"]["length"] == 24


def test_set_passwords_come_from_the_stack_settings_and_nothing_is_generated(deploy) -> None:
    resources = deploy(adminPassword="admin-value-0123456", demoPatientPassword="demo-value-0123456")

    assert resources["admin-password-version"]["secretData"]["value"] == "admin-value-0123456"
    assert resources["demo-patient-password-version"]["secretData"]["value"] == "demo-value-0123456"
    assert not any(name.endswith("-generated") for name in resources)
