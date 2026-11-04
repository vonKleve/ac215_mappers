"""MAP on Google Cloud: `pulumi up` creates or updates all of it, from the network to the app
service on Cloud Run. One module per part, each creating its resources when imported:

    config.py            the stack's settings (Pulumi.dev.yaml)
    apis.py              the Google APIs to enable
    network.py           the VPC, its subnet, the peering for Cloud SQL, the firewall
    database.py          Cloud SQL, its databases and users
    secret_store.py      the secrets in Secret Manager
    storage.py           Artifact Registry and the buckets
    service_accounts.py  one service account per workload, and what each may read
    images.py            the app, ingestion and HAPI images, built and pushed
    hapi_vm.py           the HAPI VM
    cloud_run.py         the app service and the ingestion job
"""
import pulumi

from cloud_run import app_service, ingestion_job
from database import database
from hapi_vm import fhir_server_url
from network import network, subnet
from service_accounts import app_sa, hapi_sa, ingestion_sa, pipeline_sa
from storage import data_bucket, pipeline_bucket, registry_url

# ------- outputs -------
# analogous to CloudFormation outputs

pulumi.export("app_url", app_service.uri)
pulumi.export("ingestion_job", ingestion_job.name)
pulumi.export("network", network.name)
pulumi.export("subnet", subnet.name)
pulumi.export("registry", registry_url)
pulumi.export("db_instance", database.name)
pulumi.export("db_private_ip", database.private_ip_address)
pulumi.export("data_bundles_bucket", data_bucket.name)
pulumi.export("pipeline_bucket", pipeline_bucket.name)
pulumi.export("app_service_account", app_sa.email)
pulumi.export("ingestion_service_account", ingestion_sa.email)
pulumi.export("pipeline_service_account", pipeline_sa.email)
pulumi.export("hapi_service_account", hapi_sa.email)
pulumi.export("fhir_server_url", fhir_server_url)
