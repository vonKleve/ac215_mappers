# Infrastructure

A Pulumi program (Python, run with uv) for all of MAP on Google Cloud, in project `ac215-map`,
region `us-east1`. `pulumi up` creates or updates everything:

- the network, Cloud SQL and the HAPI VM
- the secrets
- the images, which it builds and pushes
- the buckets, including `app-config` for the feature flags
- the GKE Autopilot cluster with `app`, `frontend` and the ingestion job's template, behind an HTTPS load balancer
- the `app` service and the `ingestion` job on Cloud Run, for the evaluation pipeline
- the evaluation pipeline's image, secret and permissions (the pipeline itself runs on demand)

The stack is `dev`. Its state is in `gs://ac215-map-pulumi`, and its secrets are encrypted with
the KMS key `pulumi/state`.
[`../docs/milestone-3/cloud-infrastructure.md`](../docs/milestone-4/cloud-infrastructure.md) describes
the deployed architecture, the request flow and the security model.

## Layout

```
infra/
├── Pulumi.yaml        the project; main: src/
├── Pulumi.dev.yaml    the team's stack: project, region, KMS key
├── pyproject.toml     the program's dependencies (uv.lock)
├── env/               the containers' environment, on Cloud Run and in the cluster (app.yaml, ingestion.yaml)
├── hapi/              the HAPI image's Dockerfile
├── src/               the program: __main__.py and the modules below
└── tests/             the program against Pulumi mocks: `uv run pytest`
```

## The modules

Pulumi runs `src/__main__.py` from `src/`. Each module there creates its part when `__main__.py` imports it:

| Module | What it creates |
| --- | --- |
| `config.py` | Nothing: it reads the stack's settings (`Pulumi.dev.yaml`) |
| `apis.py` | The Google APIs to enable |
| `network.py` | The VPC `map-vpc`, the subnet `10.10.0.0/24` with the GKE cluster's secondary ranges (`pods` `10.20.0.0/17`, `services` `10.20.128.0/20`), the peering for Cloud SQL, and two firewall rules: 8080 to HAPI from the subnet and the pod range, and SSH from IAP |
| `database.py` | Cloud SQL (PostgreSQL 18, private IP only) with `hapi_db`, `ehr_db_bge` (the record index, bge-base) and `ehr_db` (the earlier MiniLM index), and their users |
| `secret_store.py` | The secrets `hapi-db-password`, `database-url` and `session-secret`, generated; `wandb-api-key` from the setting `wandbApiKey`; and `admin-password` and `demo-patient-password` from `adminPassword` and `demoPatientPassword`, generated when a setting is unset |
| `storage.py` | The Artifact Registry repository `map`, and the buckets `ac215-map-data-bundles`, `ac215-map-pipeline-artifacts`, `ac215-map-patient-uploads` and `ac215-map-app-config` (the feature flags file, with object versioning) |
| `service_accounts.py` | One service account each for app, the ingestion job, the pipeline and the HAPI VM, and everything each one may read |
| `images.py` | The `app`, `frontend`, `ingestion`, `hapi` and `evaluation` images, built for amd64 and pushed |
| `hapi_vm.py` | The VM `hapi` (e2-medium, no public IP), which runs HAPI with the same settings as `compose.yaml` |
| `cloud_run.py` | The `app` service (IAM only) and the `ingestion` job, which the evaluation pipeline calls and starts, with their environment from `env/*.yaml`, and who may call or run them |
| `gke.py` | The GKE Autopilot cluster `map` in `map-vpc`, the global static IP `map-frontend-ip` for the frontend's future Ingress, the Kubernetes provider for the cluster's resources, and the two roles the nodes' account (the default Compute Engine account) needs to pull images and write logs |
| `k8s_base.py` | In the cluster's namespace `map`: the Kubernetes service accounts `app` and `ingestion`, each acting as its Google service account (Workload Identity), and app's environment as a ConfigMap and its secrets as a Secret |
| `k8s_app.py` | `app` on the cluster: its Deployment (1 vCPU, 3 GiB per pod, 0 pods while paused), the in-cluster Service `app` on port 8000, and an autoscaler from 1 to 4 pods at 60% CPU |
| `k8s_frontend.py` | `frontend` on the cluster: its Deployment (2 pods of 0.25 vCPU and 0.5 GiB, 0 while paused), forwarding the API routes to the Service `app`, the Service `frontend`, a PodDisruptionBudget that lets Autopilot move only one pod at a time, and a BackendConfig that points the load balancer's health check at `/health` |
| `k8s_ingress.py` | The cluster's public entry: an Ingress (an HTTPS load balancer, left out while paused) at `map-frontend-ip` with a Google-managed certificate for `<IP with dashes>.sslip.io` and a redirect from HTTP, and a NetworkPolicy so that only frontend's pods can call app |
| `k8s_ingestion.py` | The ingestion job on the cluster: a suspended CronJob `ingestion` with the Cloud Run job's image, command, environment and resources, and the bundles bucket mounted read-only at `data/raw` (Cloud Storage FUSE). A run starts by hand: `kubectl -n map create job ingestion-$(date +%s) --from=cronjob/ingestion` |

## Deploy

The [cloud runbook](../docs/runbooks/cloud.md) has the steps, for the team's stack or a new project, and how to pause, tear down and run the evaluation pipeline. How redeploys behave:

- **An image is rebuilt only when its build context changes.** For the app, ingestion and evaluation images, the context is the repo root, but `.dockerignore` keeps only the files their Dockerfiles copy, so a change to docs or a test cache rebuilds nothing.
- **Cloud Run runs each image by digest.** So a new revision starts only when the image changes.
- **`pulumi preview` doesn't build the images.** An image whose build context changed shows as
  an update, and the service and job show `image: [unknown]` until `pulumi up` builds it.
- **`pulumi stack history` shows which commit each update deployed.**

## Settings

| Setting | Default | What it changes |
| --- | --- | --- |
| `appInvokers` | none | The members who may call `app`, besides project Owners |
| `paused` | `false` | `true` stops Cloud SQL and the HAPI VM; `app` stays and answers with errors |
| `protect` | `true` | `false` turns off Cloud SQL's deletion protection and lets `pulumi destroy` empty the buckets |
| `wandbApiKey` | none (secret) | The W&B API key of the evaluation pipeline, set with `pulumi config set --secret` |
| `hapiMachineType` | `e2-medium` | The HAPI VM's machine type |
| `zone` | `us-east1-b` | The HAPI VM's zone |

To check that HAPI answers, open a shell on the VM through IAP, then run curl on the VM:

```bash
gcloud compute ssh hapi --zone us-east1-b --tunnel-through-iap
curl -s localhost:8080/fhir/metadata | head -c 200     # on the VM
```

## Watch out

- **Cloud SQL has deletion protection at two levels:** `deletion_protection` (Pulumi) and
  `deletion_protection_enabled` (GCP). `pulumi destroy` fails until both are off. The Cloud Run
  service and job have no protection, because they hold no data.
- **The startup script runs only at boot.** If you change it, `pulumi up` updates the VM in
  place, so reboot the VM to apply it.
- **The boot disk is ignored for changes.** A newer Container-Optimized OS image doesn't rebuild
  the VM.
- **The VM pulls HAPI's image only at boot,** from the copy in Artifact Registry
  (`hapi/Dockerfile`), because it can't reach Docker Hub.
