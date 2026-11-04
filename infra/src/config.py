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
