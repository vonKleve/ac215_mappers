# Infrastructure

A Pulumi program (Python, run with uv) for MAP's long-lived GCP resources in project
`ac215-map`, region `us-east1`. The stack is `dev`, its state is in `gs://ac215-map-pulumi`, and
its secrets are encrypted with the KMS key `pulumi/state`. The Cloud Run service and job are not
here: [`../deploy.sh`](../deploy.sh) deploys them, using this stack's outputs.

## What it creates

- `__main__.py`:
  - **Network:** the VPC `map-vpc` and its subnet `10.10.0.0/24`. Firewall rules allow port
    8080 to HAPI from the subnet, and SSH from IAP.
  - **Cloud SQL:** PostgreSQL 18 with a private IP only, holding `hapi_db` and `ehr_db`.
  - **Secrets:** the database passwords, in Secret Manager as `hapi-db-password` and
    `database-url`, and the key that signs login tokens, as `session-secret`.
  - **Storage:** the Artifact Registry repository `map`, and the buckets
    `ac215-map-data-bundles` and `ac215-map-pipeline-artifacts`.
  - **Access:** one service account each for the app, the ingestion job, the pipeline and the
    HAPI VM, with only the access each one needs.
- `hapi_vm.py`: the VM `hapi` (e2-medium, no public IP). It runs the HAPI container with the same
  settings as `compose.yaml`.

`pulumi stack output` lists what `deploy.sh` reads: the registry, network, subnet, service
accounts, the bundles bucket and `fhir_server_url`.

## Made by hand, once

- The project, billing, the state bucket, the KMS key, and the `gemini-api-key` secret.
- The HAPI image in the registry. The VM can't reach Docker Hub, so copy it before the first
  `pulumi up`:

  ```bash
  gcloud auth configure-docker us-east1-docker.pkg.dev
  docker buildx imagetools create --tag us-east1-docker.pkg.dev/ac215-map/map/hapi:v8.12.0-1 \
    docker.io/hapiproject/hapi:v8.12.0-1
  ```

## Set up a laptop

```bash
gcloud auth application-default login
gcloud auth application-default set-quota-project ac215-map
cd infra
pulumi login gs://ac215-map-pulumi
pulumi install                # creates infra/.venv
pulumi stack select dev
pulumi preview                # should show no changes
```

## Change the infrastructure

Edit the code, run `pulumi preview`, read it, then run `pulumi up`. Two settings are optional:
`pulumi config set hapiMachineType <type>` (default `e2-medium`) and `pulumi config set zone <zone>`
(default `us-east1-b`).

To check that HAPI answers, open a shell on the VM through IAP, then run curl on the VM:

```bash
gcloud compute ssh hapi --zone us-east1-b --tunnel-through-iap
curl -s localhost:8080/fhir/metadata | head -c 200     # on the VM
```

## Watch out

- **Cloud SQL has deletion protection at two levels:** `deletion_protection` (Pulumi) and
  `deletion_protection_enabled` (GCP). `pulumi destroy` fails until both are off.
- **The startup script runs only at boot.** If you change it, `pulumi up` updates the VM in place,
  so reboot the VM to apply it.
- **The boot disk is ignored for changes.** A newer Container-Optimized OS image doesn't rebuild
  the VM.
