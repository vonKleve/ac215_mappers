"""A Google Cloud Python Pulumi program"""

import pulumi
import pulumi_gcp as gcp
import pulumi_random as random

from hapi_vm import get_create_hapi_vm

gcp_config = pulumi.Config("gcp")
project = gcp_config.require("project")
region = gcp_config.require("region")

# network tag of HAPI VM
HAPI_TAG = "hapi" 
# take IPs form this range
SUBNET_RANGE = "10.10.0.0/24"
# ssh through IAP through here
IAP_RANGE = "35.235.240.0/20"

# ------- APIs -------

# GCP 'particularity': enable GCP services via enabling it's APIs
apis = [
    gcp.projects.Service(api, service=f"{api}.googleapis.com", disable_on_destroy=False)
    for api in [ "cloudresourcemanager", "iam", "compute", "run", "sqladmin", "servicenetworking",
                "artifactregistry", "secretmanager", "aiplatform", "logging" ]
]
after_apis = pulumi.ResourceOptions(depends_on=apis)

# ------- Network -------

network = gcp.compute.Network("map-vpc", auto_create_subnetworks=False, opts=after_apis)
subnet = gcp.compute.Subnetwork(
    "map-subnet", network=network.id, region=region, ip_cidr_range=SUBNET_RANGE,
    private_ip_google_access=True # VM reaches Google APIs without public IP
)

# Private services access: Cloud SQL needs peering (psa) since it runs in a network of it's own (GCP 'particularity')
psa_range = gcp.compute.GlobalAddress(
    "map-psa-range", network=network.id, purpose="VPC_PEERING", address_type="INTERNAL",
    prefix_length=16, opts=after_apis
)
psa = gcp.servicenetworking.Connection(
    "map-psa", network=network.id, service="servicenetworking.googleapis.com",
    reserved_peering_ranges=[psa_range.name],
    deletion_policy="ABANDON" # otherwise `pulumi destroy` will fail since Cloud SQL still uses it
)

gcp.compute.Firewall(
    "allow-hapi-from-subnet", network=network.id, source_ranges=[SUBNET_RANGE],
    target_tags=[HAPI_TAG], allows=[gcp.compute.FirewallAllowArgs(protocol="tcp", ports=["8080"])]
)
gcp.compute.Firewall(
    "allow-ssh-from-iap", network=network.id, source_ranges=[IAP_RANGE],
    target_tags=[HAPI_TAG], allows=[gcp.compute.FirewallAllowArgs(protocol="tcp", ports=["22"])]
)

# ------- Cloud SQL -------

database = gcp.sql.DatabaseInstance(
    "map-db",
    database_version="POSTGRES_18",
    region=region,
    deletion_protection=True, # pulumi no-delete
    settings=gcp.sql.DatabaseInstanceSettingsArgs(
        edition="ENTERPRISE", # GCP 'particularity', default is ENTERPRISE PLUS, which cannot run on small compute
        tier="db-g1-small",
        disk_type="PD_SSD",
        disk_size=10,
        deletion_protection_enabled=True, # GCP no-delete
        backup_configuration=gcp.sql.DatabaseInstanceSettingsBackupConfigurationArgs(enabled=True),
        ip_configuration=gcp.sql.DatabaseInstanceSettingsIpConfigurationArgs(
            ipv4_enabled=False, private_network=network.id
        )
    ),
    opts=pulumi.ResourceOptions(depends_on=[psa])
)


# Database setup
hapi_password = random.RandomPassword("hapi-db-password", length=32, special=False)
ehr_password = random.RandomPassword("ehr-db_password", length=32, special=False)

gcp.sql.Database("hapi-db", name="hapi_db", instance=database.name)
gcp.sql.Database("ehr-db", name="ehr_db", instance=database.name)
gcp.sql.User("hapi-user", name="hapi_admin", instance=database.name, password=hapi_password.result)
gcp.sql.User("ehr-user", name="ehr_app", instance=database.name, password=ehr_password.result)

# ------- secrets -------

def get_create_secret(secret_id: str, value: pulumi.Input[str]) -> gcp.secretmanager.Secret:
    secret = gcp.secretmanager.Secret(
        resource_name=secret_id,
        secret_id=secret_id,
        opts=after_apis,
        replication=gcp.secretmanager.SecretReplicationArgs(
            auto=gcp.secretmanager.SecretReplicationAutoArgs()
        )
    )
    gcp.secretmanager.SecretVersion(f"{secret_id}-version", secret=secret.id, secret_data=value)

    return secret

hapi_db_password = get_create_secret("hapi-db-password", hapi_password.result)
database_url = get_create_secret(
    "database-url",
    pulumi.Output.concat(
        "postgresql://ehr_app:", ehr_password.result, "@", database.private_ip_address, ":5432/ehr_db"
    )
)
# signs the login tokens (backend/src/application/sessions.py); HS256 needs at least 32 characters
session_secret = get_create_secret(
    "session-secret", random.RandomPassword("session-secret", length=64, special=False).result
)
GEMINI_KEY = f"projects/{project}/secrets/gemini-api-key" # in the project, manually created

# ------- registry and buckets -------

image_registry = gcp.artifactregistry.Repository(
    "map-registry",
    repository_id="map",
    format="DOCKER",
    location=region,
    opts=after_apis
)

def get_create_bucket(suffix: str) -> gcp.storage.Bucket:
    return gcp.storage.Bucket(
        suffix, name=f"{project}-{suffix}", location=region.upper(),
        uniform_bucket_level_access=True, # access decided by IAM on bucket lvl
        public_access_prevention="enforced" # no public access
    )

data_bucket = get_create_bucket("data-bundles")
pipeline_bucket = get_create_bucket("pipeline-artifacts")

# ------- service accounts -------

def get_create_service_account(account_id: str, description: str) -> gcp.serviceaccount.Account:
    return gcp.serviceaccount.Account(
        resource_name=account_id,
        account_id=account_id,
        display_name=description,
        opts=after_apis
    )

app_sa = get_create_service_account("map-app", "MAP API on Cloud Run")
ingestion_sa = get_create_service_account("map-ingestion", "MAP ingestion job")
pipeline_sa = get_create_service_account("map-pipeline", "MAP Vertex AI pipeline")
hapi_sa = get_create_service_account("map-hapi-vm", "MAP HAPI VM")

# grant secret access right in IAM
for name, secret_id, account in [
    ("app-reads-database-url", database_url.id, app_sa),
    ("app-reads-gemini-key", GEMINI_KEY, app_sa),
    ("app-reads-session-secret", session_secret.id, app_sa),
    ("ingestion-reads-database-url", database_url.id, ingestion_sa),
    ("hapi-reads-db-password", hapi_db_password.id, hapi_sa)
]:
    gcp.secretmanager.SecretIamMember(
        name, secret_id=secret_id, role="roles/secretmanager.secretAccessor", member=account.member
    )

# grant access to bucket
for name, target, role, account in [
    ("ingestion-reads-bundles", data_bucket, "roles/storage.objectViewer", ingestion_sa),
    ("pipeline-reads-bundles", data_bucket, "roles/storage.objectViewer", pipeline_sa),
    ("pipeline-wrties-artifacts", pipeline_bucket, "roles/storage.objectAdmin", pipeline_sa)
]:
    gcp.storage.BucketIAMMember(name, bucket=target.name, role=role, member=account.member)

# hapi writes logs and pulls the image
gcp.projects.IAMMember("hapi-writes-logs", project=project, role="roles/logging.logWriter", member=hapi_sa.member)
gcp.artifactregistry.RepositoryIamMember(
    "hapi-pulls-images", repository=image_registry.name, location=region,
    role="roles/artifactregistry.reader", member=hapi_sa.member
)

gcp.projects.IAMMember("pipeline-runs-vertex", project=project, role="roles/aiplatform.user", member=pipeline_sa.member)

# ------- HAPI VM (hapi_vm.py) -------

hapi_vm = get_create_hapi_vm(
    project=project, region=region, network_tag=HAPI_TAG, subnet_id=subnet.id,
    service_account_email=hapi_sa.email, db_ip=database.private_ip_address,
    db_password_secret=hapi_db_password.id
)

# ------- outputs -------
# analogous to CloudFormation outputs

pulumi.export("network", network.name)
pulumi.export("subnet", subnet.name)
pulumi.export("registry",
              pulumi.Output.concat(region, "-docker.pkg.dev/", project, "/", image_registry.repository_id))
pulumi.export("db_instance", database.name)
pulumi.export("db_private_ip", database.private_ip_address)
pulumi.export("data_bundles_bucket", data_bucket.name)
pulumi.export("pipeline_bucket", pipeline_bucket.name)
pulumi.export("app_service_account", app_sa.email)
pulumi.export("ingestion_service_account", ingestion_sa.email)
pulumi.export("pipeline_service_account", pipeline_sa.email)
pulumi.export("hapi_service_account", hapi_sa.email)
pulumi.export("fhir_server_url", hapi_vm.network_interfaces.apply(
    lambda nics: f"http://{nics[0].network_ip}:8080/fhir"))
