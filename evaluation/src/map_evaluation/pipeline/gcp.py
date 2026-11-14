"""The Google Cloud calls of the pipeline, over REST with google-auth, so the image needs no
Google client libraries.

In Vertex AI the steps run as the service account map-pipeline; on a laptop, `submit` runs as you
(Application Default Credentials, with the quota project set by `gcloud auth application-default`).
"""
import base64
import os
import time
from collections.abc import Callable, Generator
from urllib.parse import quote

import google.auth
import google.oauth2.id_token
import httpx
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request

SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
RUN_API = "https://run.googleapis.com/v2"
METADATA_EMAIL = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/email"


class GoogleAuth(httpx.Auth):
    """Adds the access token, refreshed when it expires, and the quota project of user credentials."""

    def __init__(self, credentials: google.auth.credentials.Credentials) -> None:
        self._credentials = credentials

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        headers: dict[str, str] = {}
        self._credentials.before_request(Request(), request.method, str(request.url), headers)
        request.headers.update(headers)
        yield request


def client() -> httpx.Client:
    credentials, _ = google.auth.default(scopes=SCOPES)
    return httpx.Client(auth=GoogleAuth(credentials), timeout=60.0)


def run_job(http: httpx.Client, project: str, region: str, job: str, *, poll_seconds: float = 15.0,
            sleep: Callable[[float], None] = time.sleep) -> dict:
    """Start a Cloud Run job as Pulumi defines it (no overrides), wait for it, return its execution."""
    response = http.post(f"{RUN_API}/projects/{project}/locations/{region}/jobs/{job}:run", json={})
    response.raise_for_status()
    operation = response.json()
    print("Started", operation.get("metadata", {}).get("name", job), flush=True)
    while not operation.get("done"):
        sleep(poll_seconds)
        response = http.get(f"{RUN_API}/{operation['name']}")
        response.raise_for_status()
        operation = response.json()
    if "error" in operation:
        raise RuntimeError(f"job {job} failed: {operation['error'].get('message')}")
    execution = operation.get("response", {})
    if execution.get("failedCount", 0) or execution.get("succeededCount", 0) < execution.get("taskCount", 1):
        raise RuntimeError(f"job {job} failed: {execution.get('name')}")
    return execution


def read_secret(http: httpx.Client, project: str, secret: str) -> str:
    response = http.get(f"https://secretmanager.googleapis.com/v1/projects/{project}/secrets/{secret}"
                        "/versions/latest:access")
    response.raise_for_status()
    return base64.b64decode(response.json()["payload"]["data"]).decode()


def read_object(http: httpx.Client, bucket: str, name: str) -> bytes:
    response = http.get(f"https://storage.googleapis.com/storage/v1/b/{bucket}/o/{quote(name, safe='')}",
                        params={"alt": "media"})
    response.raise_for_status()
    return response.content


def id_token(audience: str) -> str:
    """An identity token for a Cloud Run URL: EVAL_ID_TOKEN when set (a run from a laptop), else one
    from the metadata server, else one signed by the IAM Credentials API, in case Vertex AI's
    metadata server serves no identity tokens (map-pipeline may sign its own)."""
    if token := os.environ.get("EVAL_ID_TOKEN"):
        return token
    try:
        return google.oauth2.id_token.fetch_id_token(Request(), audience)
    except (GoogleAuthError, ValueError) as error:
        print(f"No identity token from the metadata server ({error}); asking the IAM Credentials API",
              flush=True)
    credentials, _ = google.auth.default(scopes=SCOPES)
    credentials.refresh(Request())
    email = getattr(credentials, "service_account_email", None)
    if not email or email == "default":
        email = httpx.get(METADATA_EMAIL, headers={"Metadata-Flavor": "Google"}, timeout=10.0).text
    with client() as http:
        response = http.post(f"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{email}"
                             ":generateIdToken", json={"audience": audience, "includeEmail": True})
    response.raise_for_status()
    return response.json()["token"]
