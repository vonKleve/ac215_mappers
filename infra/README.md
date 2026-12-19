# Infrastructure

A Pulumi program (Python, run with uv) for all of MAP on Google Cloud, in project `ac215-map`,
region `us-east1`. `pulumi up` creates or updates everything:

- the network, Cloud SQL and the HAPI VM
- the secrets
- the images, which it builds and pushes
- the buckets, including `app-config` for the feature flags
- the GKE Autopilot cluster with `app`, `frontend` and the ingestion job's template, behind an HTTPS load balancer
- the `app` service and the `ingestion` job on Cloud Run, which serve and load the candidate dataset for the evaluation pipeline ([The ML flow](#the-ml-flow))
- the evaluation pipeline's image, secret and permissions (the pipeline itself runs on demand)
- the sign-in that lets GitHub Actions deploy, with no key file ([Continuous deployment](#continuous-deployment)), and a read-only one for CI's DVC check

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
├── env/               the containers' environment, on Cloud Run and in the cluster (app.yaml, ingestion.yaml),
│                      and which dataset each copy of app serves (datasets.yaml)
├── hapi/              the HAPI image's Dockerfile
├── src/               the program: __main__.py and the modules below
└── tests/             the program against Pulumi mocks: `uv run pytest`
```

## The modules

Pulumi runs `src/__main__.py` from `src/`. Each module there creates its part when `__main__.py` imports it:

| Module | What it creates |
| --- | --- |
| `config.py` | Nothing: it reads the stack's settings (`Pulumi.dev.yaml`) |
| `datasets.py` | Nothing: it reads `env/datasets.yaml`, the `live` dataset (the cluster's app and CronJob) and the `candidate` (the Cloud Run app and job). A name that isn't listed there stops `pulumi up` before anything deploys |
| `apis.py` | The Google APIs to enable |
| `network.py` | The VPC `map-vpc`, the subnet `10.10.0.0/24` with the GKE cluster's secondary ranges (`pods` `10.20.0.0/17`, `services` `10.20.128.0/20`), the peering for Cloud SQL, and two firewall rules: 8080 to HAPI from the subnet and the pod range, and SSH from IAP |
| `database.py` | Cloud SQL (PostgreSQL 18, private IP only) with `hapi_db`, `ehr_db_bge` (the record index, bge-base) and `ehr_db` (the earlier MiniLM index), and their users |
| `secret_store.py` | The secrets `hapi-db-password`, `database-url` and `session-secret`, generated; `wandb-api-key` from the setting `wandbApiKey`; and `admin-password` and `demo-patient-password` from `adminPassword` and `demoPatientPassword`, generated when a setting is unset |
| `storage.py` | The Artifact Registry repository `map`, and the buckets `ac215-map-data-bundles`, `ac215-map-pipeline-artifacts`, `ac215-map-patient-uploads` and `ac215-map-app-config` (the feature flags file, with object versioning) |
| `service_accounts.py` | One service account each for app, the ingestion job, the pipeline and the HAPI VM, and everything each one may read |
| `images.py` | The `app`, `frontend`, `ingestion`, `hapi` and `evaluation` images, built for amd64 and pushed |
| `hapi_vm.py` | The VM `hapi` (e2-medium, no public IP), which runs HAPI with the same settings as `compose.yaml` |
| `cloud_run.py` | The `app` service (IAM only) and the `ingestion` job, which the evaluation pipeline calls and starts, with their environment from `env/*.yaml`, and who may call or run them. Both serve and load the candidate dataset |
| `gke.py` | The GKE Autopilot cluster `map` in `map-vpc`, the global static IP `map-frontend-ip` for the frontend's future Ingress, the Kubernetes provider for the cluster's resources, and the two roles the nodes' account (the default Compute Engine account) needs to pull images and write logs |
| `k8s_base.py` | In the cluster's namespace `map`: the Kubernetes service accounts `app` and `ingestion`, each acting as its Google service account (Workload Identity), and app's environment (with the live dataset) as a ConfigMap and its secrets as a Secret |
| `k8s_app.py` | `app` on the cluster: its Deployment (1 vCPU, 3 GiB per pod, 0 pods while paused), the in-cluster Service `app` on port 8000, and an autoscaler from 1 to 4 pods at 60% CPU |
| `k8s_frontend.py` | `frontend` on the cluster: its Deployment (2 pods of 0.25 vCPU and 0.5 GiB, 0 while paused), forwarding the API routes to the Service `app`, the Service `frontend`, a PodDisruptionBudget that lets Autopilot move only one pod at a time, and a BackendConfig that points the load balancer's health check at `/health` |
| `k8s_ingress.py` | The cluster's public entry: an Ingress (an HTTPS load balancer, left out while paused) at `map-frontend-ip` with a Google-managed certificate for `<IP with dashes>.sslip.io` and a redirect from HTTP, and a NetworkPolicy so that only frontend's pods can call app |
| `github_deploy.py` | How CD signs in: the Workload Identity pool `github` and its provider, which admit only `cd.yml` on master of this repository, the service account `map-deployer` with the 14 roles `pulumi up` and the ML flow need, and its use of the KMS key `pulumi/state`. And CI's read-only sign-in: the pool `github-ci`, whose provider admits `ci.yml` on any branch, and whose tokens may act only as `map-dvc-reader`, which has no role in the project |
| `k8s_ingestion.py` | The ingestion job on the cluster: a suspended CronJob `ingestion` with the Cloud Run job's image, command, environment and resources, loading the live dataset, and the bundles bucket mounted read-only at `data/raw` (Cloud Storage FUSE). A run starts by hand: `kubectl -n map create job ingestion-$(date +%s) --from=cronjob/ingestion` |

## Deploy

The [cloud runbook](../docs/runbooks/cloud.md) has the steps, for the team's stack or a new project, and how to pause, tear down and run the evaluation pipeline. How redeploys behave:

- **An image is rebuilt only when its build context changes.** For the app, ingestion and evaluation images, the context is the repo root, but `.dockerignore` keeps only the files their Dockerfiles copy, so a change to docs or a test cache rebuilds nothing.
- **Cloud Run runs each image by digest.** So a new revision starts only when the image changes.
- **`pulumi preview` doesn't build the images.** An image whose build context changed shows as
  an update, and the service and job show `image: [unknown]` until `pulumi up` builds it.
- **`pulumi stack history` shows which commit each update deployed.**

## Continuous deployment

**Paused since 19 December 2026.** The team's stack is torn down
([cloud-cleanup.md](../docs/runbooks/cloud-cleanup.md#3-tear-down), level 3), so `cd.yml` no longer
runs after CI: only "Run workflow" starts it. To turn CD back on, redeploy the stack
([cloud runbook](../docs/runbooks/cloud.md), steps 3 to 5), then put back the `workflow_run` trigger
at the top of `cd.yml`.

[`.github/workflows/cd.yml`](../.github/workflows/cd.yml) deploys master. After CI passes on a push
to master, it runs `pulumi up` on `dev` as `map-deployer`, checks the deployed app, and rolls back
when the deploy or the check fails. The Actions tab shows each run; "Run workflow" on master deploys
master's newest commit the same way.

| Step | What happens |
| --- | --- |
| Sign in | Workload Identity Federation (`github_deploy.py`): Google trades the run's GitHub token for a short-lived token of `map-deployer`, only for `cd.yml` on master of this repository. There is no key file |
| Decide | Only master's newest commit deploys, since CI runs can finish out of order. Nothing deploys when only Markdown and `docs/` changed since the deployed commit (the stack output `commit`) |
| Deploy | `pulumi up`, which rebuilds only the images whose inputs changed. Kubernetes starts a new `app` pod before it stops an old one, and the old pod serves until the new one passes its readiness probe |
| Check | The [HTTP API suite](../backend/tests/http_api/README.md) without the tests that write: 14 tests through `kubectl port-forward` to the Service `app` (every route), then 9 through the public URL (the routes nginx forwards). It logs in with the two passwords from Secret Manager and asks the real model one question each time |
| Tag | Each checked image (`app`, `ingestion`, `frontend`) gets the commit as a tag, next to `:latest` |
| Roll back | When the deploy or the check fails: `pulumi up` again from the commit that ran before, and the run still fails, so the team sees it. Skipped when that commit is unknown, `+dirty`, or older than CD: then roll back by hand (below) |
| ML flow | Job `ml-flow`, after a deploy that passed its check: when the candidate dataset isn't the live one and the deploy changed `env/datasets.yaml` or a data pointer, it evaluates the candidate and, if it passes, opens the pull request that promotes it ([The ML flow](#the-ml-flow)) |

**Paused stacks.** CD never resumes a paused stack. When the stack is paused (the stack output
`paused`, from the last `pulumi up`), or master's `Pulumi.dev.yaml` says `paused: "true"`, CD deploys
it still paused and skips the check. Pause and resume from a laptop as before
([cloud runbook](../docs/runbooks/cloud.md#pause-and-resume)), on an up-to-date master (`git pull`
first): a laptop's `pulumi up` deploys its own checkout, so an older one would undo what CD deployed.
If master's `Pulumi.dev.yaml` says `"true"`, commit `"false"` before resuming.

**Laptop deploys.** `pulumi up` from a laptop still works, and the next merge deploys master over
it. If two updates overlap, Pulumi's lock stops the second; a CD run stopped that way changes nothing
and rolls nothing back.

**What `map-deployer` may do.** Everything the stack manages, IAM included, so in effect about what a
project Owner can. That is why only `cd.yml` on master can sign in as it, and why its roles are a
list in `github_deploy.py`: a new kind of resource needs a new role there, in a reviewed change. It
admits every token of the pool `github` that names this repository, which is why CI's read-only
sign-in has a pool of its own: a provider for `ci.yml` in `github` would let any pull request deploy.

### Set up once

With this program on master, an Owner of `ac215-map` runs `pulumi up` from a clean checkout of
master, and the repository's owner sets the two variables. In a repository owned by a personal
account, such as this one, only the owner can set Actions variables; collaborators can't, even with
write access.

```bash
cd infra
pulumi up   # creates the pool, its provider, map-deployer and its roles, and the outputs CD reads
gh variable set GCP_WORKLOAD_IDENTITY_PROVIDER --body "$(pulumi stack output github_workload_identity_provider)"
gh variable set GCP_DEPLOY_SERVICE_ACCOUNT --body "$(pulumi stack output deploy_service_account)"
```

If `gh` answers `HTTP 404: Not Found`, it is signed in to an account that can't see the repository.
Then add the two variables in the web UI instead: Settings, Secrets and variables, Actions,
Variables, New repository variable, with the values of the two outputs.

Until both variables exist, CD skips every run. Then "Run workflow" on the CD workflow's page deploys
master once, as a test. If a laptop has already deployed master's commit, that run only signs in, reads
the state and stops with "already deployed"; the next merge that changes code is the first full
deploy. The first CD run can rebuild images that a laptop built, for example when a
Windows checkout has other line endings, and so roll out new pods.

### Read-only sign-in for CI's DVC check

CI's DVC job checks that every pointer's data is in the DVC bucket, `gs://map-ac215-dvc`. It signs in
through the pool `github-ci` as `map-dvc-reader`. The bucket is in another project (`map-ac215`), so
its owner grants the access there, once `pulumi up` has created the account, and the repository's
owner sets two variables. Until both variables exist, the job checks only `.dvc/config` and says so.

```bash
gcloud storage buckets add-iam-policy-binding gs://map-ac215-dvc --role=roles/storage.objectViewer \
  --member=serviceAccount:map-dvc-reader@ac215-map.iam.gserviceaccount.com
gh variable set GCP_CI_WORKLOAD_IDENTITY_PROVIDER --body "$(pulumi stack output ci_workload_identity_provider)"
gh variable set GCP_DVC_READER_SERVICE_ACCOUNT --body "$(pulumi stack output dvc_reader_service_account)"
```

Without `gh`, add the two variables in the web UI as above. `map-deployer` has the same read access
to the DVC bucket, for the ML flow (granted on December 11).

### Roll back by hand

Deploy the last commit that worked (its CD run on the Actions tab, or `pulumi stack history`):

```bash
git switch --detach <commit>
cd infra && pulumi up
git switch master
```

The next merge to master deploys master again.

## The ML flow

[`env/datasets.yaml`](env/datasets.yaml) lists the datasets MAP can serve (each one's folder in
`data/raw` and, optionally, its patients) and names two of them: `live`, which the cluster's `app`
serves to visitors, and `candidate`, which the Cloud Run copy of `app` serves and its ingestion job
loads. Both indexes are in the same database, kept apart by the dataset name (chunks are keyed by
dataset and ID). When nothing is being tried, `candidate` is `live`.

To try new data:

1. Push it with DVC (`data-versioning/README.md`, "Making a new version"), list it in
   `env/datasets.yaml` and set `candidate` to it, in one pull request. The candidate must include the
   evaluation sets' patients (the 5 demo patients), or the evaluation has nothing to score.
2. Merge. CD deploys as usual, which points the Cloud Run app and job at the candidate. Then the job
   `ml-flow` copies the candidate's folder from DVC into the bundles bucket and starts the evaluation
   pipeline ([evaluation pipeline](../docs/milestone-4/evaluation-pipeline.md)) with `--wait`: the
   Cloud Run job loads the candidate, then Tier 1 and Tier 2 score the Cloud Run app, each with its
   gate. Patient files come from the candidate's folder (the stack output `candidate_folder`).
3. If both gates pass, `ml-flow` opens a pull request, `ml-flow/promote-<candidate>`, that sets
   `live` to it, with a link to the pipeline run. Merging it is the promotion: CD moves the cluster's
   `app` to the candidate. Reverting that merge rolls back. If a gate fails, the job fails and the
   live app is untouched; fix the data or set `candidate` back to `live`.

Pull requests opened by GitHub Actions don't start CI themselves; the change is one line of
`env/datasets.yaml`, which CD deploys and checks after the merge. The job needs, once, **Settings →
Actions → General → "Allow GitHub Actions to create and approve pull requests"** (the repository's
owner). An evaluation keeps CD busy until it ends (up to two hours), so later deploys wait for it.

## Settings

| Setting | Default | What it changes |
| --- | --- | --- |
| `appInvokers` | none | The members who may call `app`, besides project Owners |
| `paused` | `false` | `true` stops Cloud SQL and the HAPI VM; `app` stays and answers with errors. CD keeps a paused stack paused |
| `protect` | `true` | `false` turns off Cloud SQL's deletion protection and lets `pulumi destroy` empty the buckets |
| `wandbApiKey` | none (secret) | The W&B API key of the evaluation pipeline, set with `pulumi config set --secret` |
| `hapiMachineType` | `e2-medium` | The HAPI VM's machine type |
| `zone` | `us-east1-b` | The HAPI VM's zone |
| `datasetsFile` | `env/datasets.yaml` | Another datasets file (the tests use it) |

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
