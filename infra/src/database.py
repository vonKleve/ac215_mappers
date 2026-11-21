"""Cloud SQL: one PostgreSQL instance with a private IP only. It holds hapi_db for HAPI and
ehr_db_bge for the record index (bge-base, 768 dimensions); the ingestion job creates its tables.
ehr_db holds the earlier MiniLM index (384): a table stores one vector size, so each embedding
model gets its own database, as in compose.bge.yaml."""
import pulumi
import pulumi_gcp as gcp
import pulumi_random as random

from config import paused, protect, region
from network import network, psa

database = gcp.sql.DatabaseInstance(
    "map-db",
    database_version="POSTGRES_18",
    region=region,
    deletion_protection=protect, # pulumi no-delete
    settings=gcp.sql.DatabaseInstanceSettingsArgs(
        edition="ENTERPRISE", # GCP 'particularity', default is ENTERPRISE PLUS, which cannot run on small compute
        tier="db-g1-small",
        # NEVER stops the instance; its disk still bills
        activation_policy="NEVER" if paused else "ALWAYS",
        disk_type="PD_SSD",
        disk_size=10,
        deletion_protection_enabled=protect, # GCP no-delete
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
ehr_db_bge = gcp.sql.Database("ehr-db-bge", name="ehr_db_bge", instance=database.name)
gcp.sql.User("hapi-user", name="hapi_admin", instance=database.name, password=hapi_password.result)
gcp.sql.User("ehr-user", name="ehr_app", instance=database.name, password=ehr_password.result)
