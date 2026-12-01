# Run MAP on Google Cloud

This runbook deploys MAP into a Google Cloud project with one `pulumi up`, loads the demo patients, and checks that `app` answers. Replace `PROJECT` and `REGION` with your values, for example `my-map` and `us-east1`. The last sections redeploy, pause and tear down the stack.

## Prerequisites

- gcloud, Pulumi, uv, jq, and Docker with buildx. Docker needs a few GB of free disk, because Pulumi builds the images on your machine.
- A Google Cloud project with billing, where you have the Owner role.
- The FHIR bundles in `data/raw/synthea-boston-v2`. Pull them with `docker compose run --rm -T dvc dvc pull data/raw/synthea-boston-v2`, which needs read access to the team's DVC bucket. Or generate them with `docker compose --profile seed run --rm synthea-generator`.

## 1. Sign in

```bash
gcloud auth login
gcloud auth application-default login   # Pulumi uses these credentials
gcloud config set project PROJECT
gcloud auth application-default set-quota-project PROJECT
```

## 2. Create the state bucket and the stack (once per project)

`STACK` is any name, for example `dev`. The passphrase encrypts the stack's secrets: Pulumi asks for it on every run, or reads `PULUMI_CONFIG_PASSPHRASE`. To use a Cloud KMS key instead, pass `--secrets-provider gcpkms://projects/PROJECT/locations/REGION/keyRings/<ring>/cryptoKeys/<key>`. Two settings are optional: `zone`, the HAPI VM's zone (default `REGION-b`), and `hapiMachineType` (default `e2-medium`).

```bash
gcloud services enable storage.googleapis.com
gcloud storage buckets create gs://PROJECT-pulumi --location=REGION
gcloud storage buckets update gs://PROJECT-pulumi --versioning
pulumi login gs://PROJECT-pulumi
cd infra && pulumi install
pulumi stack init STACK --secrets-provider passphrase
pulumi config set gcp:project PROJECT
pulumi config set gcp:region REGION
```

**The team's stack already exists.** For stack `dev` in project `ac215-map`, run step 1 with `PROJECT=ac215-map`, then replace step 2 with:

```bash
pulumi login gs://ac215-map-pulumi
cd infra && pulumi install && pulumi stack select dev
```

## 3. Deploy

Run this and every later command from `infra/`. `pulumi up` builds the `app`, `ingestion` and `hapi` images from your working tree, uncommitted changes included, and pushes them. A failed build stops it before Cloud Run changes. Set the [login passwords](#passwords) first, or Pulumi generates them. [If something fails](#if-something-fails) lists common errors.

```bash
pulumi preview   # builds nothing; a changed image shows as [unknown]
pulumi up
```

## 4. Give access

Add each caller to `appInvokers`, then apply. Project Owners can call `app` without this. `pulumi config get appInvokers` shows the list, so use the next free index. Reading logs and traces also needs `roles/logging.viewer` and `roles/cloudtrace.user`, which Pulumi doesn't grant.

```bash
pulumi config set --path 'appInvokers[0]' user:<tf-email>
pulumi up
```

## 5. Load the data

Upload the bundles, then run the `ingestion` job. It loads 5 demo patients into HAPI and the record index in Cloud SQL, as dataset `synthea-boston-v2-demo`. A failed run can be started again: it skips what is already loaded.

```bash
gcloud storage rsync -r ../data/raw/synthea-boston-v2 \
  gs://$(pulumi stack output data_bundles_bucket)/synthea-boston-v2
gcloud run jobs execute ingestion --region REGION --wait
```

## 6. Check that it works

Start a local proxy that adds your identity token to each call, and keep it running. If its first run fails with `cloud-run-proxy binary not installed`, run it again.

```bash
gcloud run services proxy app --region REGION --port 8090
```

In a second terminal, log in as a demo patient and ask one question. The demo patients' password is the secret `demo-patient-password`. The answer can take a few minutes. [api.md](api.md) has more calls, which work through the same proxy.

```bash
API=http://localhost:8090
DEMO_PASSWORD=$(gcloud secrets versions access latest --secret=demo-patient-password)
SESSION=$(curl -s -H 'Content-Type: application/json' \
  -d "{\"role\": \"patient\", \"patient_id\": \"bff9d9d5-ee3d-d852-9c67-36d8361a4a4a\", \"password\": \"$DEMO_PASSWORD\"}" \
  $API/api/v1/auth/login | jq -r .token)
curl -s -i -H "X-MAP-Session: $SESSION" -H 'Content-Type: application/json' \
  -d '{"messages": [{"role": "user", "content": "What is my latest LDL cholesterol?"}]}' \
  $API/api/v1/me/ask
```

A working stack answers with HTTP 200 and an answer that cites a record. Example screenshots: [the proxy](../milestone-3/images/curl-cloud-setup-proxy.png), [login and question](../milestone-3/images/curl-cloud-via-local-proxy.png).

## 7. Optional: run the frontend against the cloud

The frontend isn't deployed to the cloud. To use it with the deployed `app`, run its dev server on your machine, pointed at the proxy from step 6. It needs Node.js 22. In another terminal, from the repo root, run the commands below. Then open http://localhost:5173 and log in with a demo patient ID, for example `bff9d9d5-ee3d-d852-9c67-36d8361a4a4a`, and the value of the secret `demo-patient-password`, or as the admin with the value of `admin-password`.

```bash
cd frontend
npm ci                                       # once
API_UPSTREAM=http://localhost:8090 npm run dev
```

The two passwords are in Secret Manager:

```bash
gcloud secrets versions access latest --secret=admin-password
gcloud secrets versions access latest --secret=demo-patient-password
```

The browser calls only the dev server, which forwards `/api/` to the proxy, and the proxy adds your identity token.

## Passwords

The login uses two passwords, kept as the secrets `admin-password` (the admin) and `demo-patient-password` (every patient that did not choose its own password, such as the Synthea patients). Each must have 15 to 128 characters, or `app` fails at start-up. Set them before the first `pulumi up`:

```bash
pulumi config set --secret adminPassword '<value>'
pulumi config set --secret demoPatientPassword '<value>'
```

When a setting is unset, Pulumi generates that password. Either way, this shows the current values:

```bash
gcloud secrets versions access latest --secret=admin-password
gcloud secrets versions access latest --secret=demo-patient-password
```

A changed value reaches `app` only when its instances restart, because Cloud Run reads `latest` at instance start. A `pulumi up` that changes only a password deploys no new revision, so start one yourself:

```bash
gcloud run services update app --region REGION --update-labels=passwords-changed=$(date +%s)
```

The evaluation pipeline reads `admin-password` at each run.

## Run the evaluation pipeline

The pipeline runs on Vertex AI Pipelines in 4 steps:
1. Run the `ingestion` job, which only adds missing data to the live Cloud SQL and HAPI.
2. Keep the Tier 1 questions of the patients `app` serves.
3. Score the record search through `app`, and log the run to W&B.
4. Fail the run when Recall@8 on the dev questions is under 0.7.

The stack must not be paused.

Once, add the W&B API key and deploy:

```bash
pulumi config set --secret wandbApiKey <key>
pulumi up
```

Start a run from `infra/`. The command prints the run's link. `--wait` waits for the end, and fails unless the run succeeds:

```bash
pulumi stack output --json | uv run --project ../evaluation \
  python -m map_evaluation.pipeline submit --stack-outputs - --wait
```

The W&B run is in project `map-eval` of the team `hkdubu-harvard-university`, group `vertex-pipeline`. The step `3 evaluate search` logs its link. A run costs $0.03, plus a few minutes of a small machine for each step, and calls no LLM. Each step's machine stops when the step ends.

## Redeploy

After a code or settings change, run `pulumi up` from `infra/` again. It deploys your working tree, so commit first: then the deployed revision matches a commit. The loaded data stays; load it again (step 5) only after a teardown.

## Pause and resume

Pausing stops the HAPI VM and Cloud SQL, so only storage bills: their disks, the buckets and the images. `app` stays deployed, and answers with a 503 until you resume. Resuming starts Cloud SQL first, then the VM. HAPI answers a few minutes later. Docker must run, because every `pulumi up` also checks the images.

```bash
pulumi config set paused true && pulumi up    # pause
pulumi config set paused false && pulumi up   # resume
```

## Switch features live

Three flags limit the demo's use and cost. They are read from a file in the config bucket, so a change needs no deploy.

| Flag | Default | Effect |
|---|---|---|
| `chat` | `true` | `false`: `POST /api/v1/me/ask` answers 503 `feature_paused`, "Chat is paused." |
| `signup` | `true` | `false`: `POST /api/v1/patients` answers 503 `feature_paused`, "Sign-up is closed right now." |
| `daily_question_limit` | `DAILY_QUESTION_LIMIT` in `infra/env/app.yaml` (1000) | Once this many questions have been asked on a UTC day, `POST /api/v1/me/ask` answers 429 `daily_limit` until the next day |

```bash
FLAGS=$(pulumi stack output feature_flags)              # gs://PROJECT-app-config/flags.json
echo '{"chat": false}' | gcloud storage cp - "$FLAGS"   # pause chat; the other flags keep their defaults
gcloud storage cat "$FLAGS"                             # what is set now
gcloud storage rm "$FLAGS"                              # back to the defaults
```

Every instance picks up a change within 30 seconds. A file with only some keys leaves the other flags at their defaults, and without the file all flags are at their defaults. If the file has an unknown key or a wrong type, `app` ignores the whole file and keeps the last good flags (the log shows `feature_flags_unreadable`). The bucket keeps every version of the file: `gcloud storage ls -a "$FLAGS"`. `map-app` can only read the file, so write it with your own account.

The default limit is `DAILY_QUESTION_LIMIT` in `infra/env/app.yaml`. Changing that value needs `pulumi up`; the `daily_question_limit` flag does not.

## Tear down

Teardown deletes everything `pulumi up` created, including the database and the uploaded bundles. It keeps the project, the state bucket, the KMS key and the enabled APIs, so steps 3 to 5 redeploy into the same project. If the stack is paused, resume it first. Each command is safe to rerun. If `pulumi destroy` stops partway, run it again.

```bash
pulumi config set protect false
pulumi up                        # turns off Cloud SQL's deletion protection, lets destroy empty the buckets
pulumi destroy
pulumi config set protect true   # the next deploy is protected again
```

To remove everything, Pulumi's state included, delete the project instead: `gcloud projects delete PROJECT`.

## Where to look

- **Logs:** Logs Explorer, with `resource.type="cloud_run_revision" resource.labels.service_name="app"` for `app`, or `resource.type="cloud_run_job"` for `ingestion`.
- **Traces:** Trace Explorer, filtered by the `X-Trace-ID` header of a response. [observability-cloud.md](../milestone-3/observability-cloud.md#how-to-access-logs-and-traces) has the queries and console links.

## If something fails

| Symptom | Cause and fix |
|---|---|
| `pulumi up` fails because an API is not enabled | Enabling an API takes a minute to propagate. Wait, then run `pulumi up` again. |
| The image build fails with `no space left on device` | Free Docker's disk, or give its VM a larger disk. |
| `curl` gets a 403 | Your account can't call `app`. Add it to `appInvokers` (step 4). |
| Login answers 401 `login_failed` with the right patient ID | The password is wrong, or `app` still runs with an old value: Cloud Run reads the secrets when an instance starts ([Passwords](#passwords)). Check it with `gcloud secrets versions access latest --secret=demo-patient-password` (or `admin-password`). |
| `pulumi up` fails because the new `app` revision doesn't start, and its log says `ADMIN_PASSWORD must be 15 to 128 characters.` (or the same for `DEMO_PATIENT_PASSWORD`) | Set a longer value with `pulumi config set --secret adminPassword '<value>'` (or `demoPatientPassword`), then run `pulumi up` again. |
| `/api/v1/auth/patients` is empty, or a question finds no records | The data isn't loaded yet (step 5). |
| Calls fail with 503 and `hapi_unavailable` or `postgres_unavailable` | The stack is paused, or still starting after a resume. Resume it, or wait a few minutes. |
| `pulumi destroy` fails on the `map-vpc-*` network or `map-psa-range-*`, because a peering still uses it | Pulumi leaves Cloud SQL's peering in place (`deletion_policy="ABANDON"` in `infra/src/network.py`). Delete it, then run `pulumi destroy` again: `gcloud compute networks peerings delete servicenetworking-googleapis-com --network NETWORK`, where `NETWORK` is the `map-vpc-*` network. |
| `pulumi up` fails on an image with `booting builder: context deadline exceeded` | Docker's builder was slow to start, which can happen on the first deploy from a machine, when all four images build at once. Run `pulumi up` again: it reuses the images that did build. Until it succeeds, Cloud Run may not be updated. |
| Chat answers "Chat is paused", or sign-up "Sign-up is closed right now" (503 `feature_paused`), or a question gets 429 `daily_limit` | An operator switched the feature off or the day's limit is reached. Check the file with `gcloud storage cat "$FLAGS"`, then set the flag or remove the file ([Switch features live](#switch-features-live)). |
| A question fails with `model_error`, and the log shows HTTP 403 or 404 from Vertex AI | A new IAM grant can take a few minutes to apply, so retry first. Otherwise `map-app` lacks `roles/aiplatform.user`, or the model isn't served at `GOOGLE_CLOUD_LOCATION` in `infra/env/app.yaml`. `gemini-3.1-flash-lite` needs `global`. |
