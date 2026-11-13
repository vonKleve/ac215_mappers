"""The HAPI FHIR server: a VM with no public IP that runs the same image as Compose."""
import pulumi
import pulumi_gcp as gcp

from config import hapi_machine_type, paused, zone
from database import database
from images import hapi_image, hapi_image_name
from network import HAPI_TAG, subnet
from secret_store import hapi_db_password
from service_accounts import hapi_sa

# Runs at every boot. Container-Optimized OS has no gcloud, so the script calls the Google
# APIs with the VM's own token from the metadata server. It retries, because new IAM grants
# can take a minute to apply.
STARTUP_SCRIPT = r"""#!/bin/bash
set -uo pipefail
md() { curl -sf -H "Metadata-Flavor: Google" "http://metadata.google.internal/computeMetadata/v1/$1"; }
token() { md instance/service-accounts/default/token | sed -E 's/.*"access_token":"([^"]+)".*/\1/'; }

DB_IP=$(md instance/attributes/db-ip)
IMAGE=$(md instance/attributes/hapi-image)
SECRET=$(md instance/attributes/db-password-secret)
export HOME=/var/lib/hapi && mkdir -p "$HOME"   # docker login needs a writable home

until PASSWORD=$(curl -sf -H "Authorization: Bearer $(token)" \
        "https://secretmanager.googleapis.com/v1/${SECRET}/versions/latest:access" \
        | sed -n -E 's/.*"data": *"([^"]+)".*/\1/p' | base64 -d) && [ -n "$PASSWORD" ]; do
  echo "waiting for access to ${SECRET}"; sleep 10
done
until token | docker login -u oauth2accesstoken --password-stdin "https://${IMAGE%%/*}" \
      && docker pull "$IMAGE"; do
  echo "waiting for access to ${IMAGE}"; sleep 10
done

# The password goes in a file in memory (/run), not on the command line
umask 077
cat > /run/hapi.env <<ENV
SPRING_DATASOURCE_URL=jdbc:postgresql://${DB_IP}:5432/hapi_db
SPRING_DATASOURCE_USERNAME=hapi_admin
SPRING_DATASOURCE_PASSWORD=${PASSWORD}
SPRING_DATASOURCE_DRIVER_CLASS_NAME=org.postgresql.Driver
HIBERNATE_DIALECT=ca.uhn.fhir.jpa.model.dialect.HapiFhirPostgresDialect
LOGGING_LEVEL_ROOT=ERROR
ENV
docker rm -f hapi 2>/dev/null
docker run -d --name hapi --restart always -p 8080:8080 --env-file /run/hapi.env "$IMAGE"
rm -f /run/hapi.env
"""


hapi_vm = gcp.compute.Instance(
    "hapi",
    name="hapi",
    machine_type=hapi_machine_type,
    zone=zone,
    tags=[HAPI_TAG],
    boot_disk=gcp.compute.InstanceBootDiskArgs(
        initialize_params=gcp.compute.InstanceBootDiskInitializeParamsArgs(image="cos-cloud/cos-stable")),
    # No access_configs: the VM gets no public IP
    network_interfaces=[gcp.compute.InstanceNetworkInterfaceArgs(subnetwork=subnet.id)],
    service_account=gcp.compute.InstanceServiceAccountArgs(email=hapi_sa.email, scopes=["cloud-platform"]),
    metadata={
        "startup-script": STARTUP_SCRIPT,       # changing it updates the VM in place; reboot to rerun
        "google-logging-enabled": "true",       # container output goes to Cloud Logging
        "db-ip": database.private_ip_address,
        "hapi-image": hapi_image_name,          # pulled at boot, so pushed first
        "db-password-secret": hapi_db_password.id,
    },
    allow_stopping_for_update=True,   # lets Pulumi stop the VM to change its machine type
    # Stopped, only the disk bills. The VM depends on Cloud SQL (db-ip), so on resume Pulumi starts
    # Cloud SQL first, and HAPI finds its database when the startup script runs
    desired_status="TERMINATED" if paused else "RUNNING",
    # cos-stable is an image family: a newer image must not make Pulumi rebuild the VM
    opts=pulumi.ResourceOptions(ignore_changes=["bootDisk"], depends_on=[hapi_image]),
)

# What app and the ingestion job call: HAPI on the VM's private IP
fhir_server_url = hapi_vm.network_interfaces.apply(lambda nics: f"http://{nics[0].network_ip}:8080/fhir")
