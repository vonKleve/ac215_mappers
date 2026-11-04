"""The secrets, in Secret Manager. Pulumi generates every value except the Gemini key, so nobody
types or sees them. (Not named secrets.py, which would hide Python's own secrets module.)"""
import pulumi
import pulumi_gcp as gcp
import pulumi_random as random

from apis import after_apis
from config import project
from database import database, ehr_password, hapi_password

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
GEMINI_KEY_ID = "gemini-api-key"
GEMINI_KEY = f"projects/{project}/secrets/{GEMINI_KEY_ID}" # in the project, manually created
