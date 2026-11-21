"""The secrets, in Secret Manager. Pulumi generates every value, so nobody types or sees them,
except the W&B key, which comes from the stack setting wandbApiKey.
(Not named secrets.py, which would hide Python's own secrets module.)"""
import pulumi
import pulumi_gcp as gcp
import pulumi_random as random

from apis import after_apis
from config import wandb_api_key
from database import database, ehr_db_bge, ehr_password, hapi_password

# Each secret's current version. Cloud Run reads a secret as "latest" when an instance starts, so
# cloud_run.py waits for these: a changed value exists before the new revision starts
secret_versions: list[gcp.secretmanager.SecretVersion] = []

def get_create_secret(secret_id: str, value: pulumi.Input[str]) -> gcp.secretmanager.Secret:
    secret = gcp.secretmanager.Secret(
        resource_name=secret_id,
        secret_id=secret_id,
        opts=after_apis,
        replication=gcp.secretmanager.SecretReplicationArgs(
            auto=gcp.secretmanager.SecretReplicationAutoArgs()
        )
    )
    secret_versions.append(
        gcp.secretmanager.SecretVersion(f"{secret_id}-version", secret=secret.id, secret_data=value))

    return secret

hapi_db_password = get_create_secret("hapi-db-password", hapi_password.result)
database_url = get_create_secret(
    "database-url",
    pulumi.Output.concat(
        "postgresql://ehr_app:", ehr_password.result, "@", database.private_ip_address, ":5432/",
        ehr_db_bge.name,
    )
)
# signs the login tokens (backend/src/application/sessions.py); HS256 needs at least 32 characters
session_secret = get_create_secret(
    "session-secret", random.RandomPassword("session-secret", length=64, special=False).result
)
# the evaluation pipeline logs its runs to W&B with this key (evaluation/src/map_evaluation/pipeline)
wandb_secret = get_create_secret("wandb-api-key", wandb_api_key) if wandb_api_key is not None else None
