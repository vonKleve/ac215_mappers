"""The stack's settings, from Pulumi.dev.yaml. Change one with `pulumi config set <key> <value>`."""
import pulumi

gcp_config = pulumi.Config("gcp")
project = gcp_config.require("project")
region = gcp_config.require("region")

config = pulumi.Config()
zone = config.get("zone") or f"{region}-b"
# e2-medium (4 GB): loading the largest patient bundle needs more than e2-small's 2 GB
hapi_machine_type = config.get("hapiMachineType") or "e2-medium"
# Who may call app, e.g. ["user:someone@example.edu"]. Project Owners can call it anyway
app_invokers: list[str] = config.get_object("appInvokers") or []
# true stops the HAPI VM and Cloud SQL, so only storage bills. app stays and answers with errors;
# frontend stays but is no longer public (cloud_run.py)
paused = config.get_bool("paused") or False
# Deletion protection: Cloud SQL can't be deleted, and destroy keeps the buckets' files. On unless
# set to false, which only a teardown does
protect = config.get_bool("protect") is not False
# The W&B API key of the evaluation pipeline: `pulumi config set --secret wandbApiKey <key>`.
# Without it, Pulumi makes no wandb-api-key secret, and the pipeline's evaluate step fails
wandb_api_key = config.get_secret("wandbApiKey")
# The two passwords of the login (backend/src/application/passwords.py), 15 to 128 characters each:
#   pulumi config set --secret adminPassword '<value>'
#   pulumi config set --secret demoPatientPassword '<value>'
# adminPassword is the admin's; demoPatientPassword is every patient's that has not chosen its own
# (the Synthea patients). When one is unset, Pulumi generates it (see secret_store.py)
admin_password = config.get_secret("adminPassword")
demo_patient_password = config.get_secret("demoPatientPassword")
