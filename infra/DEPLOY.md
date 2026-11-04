# Deploying MAP to Google Cloud

These steps deploy MAP into any Google Cloud project. One `pulumi up` creates all of it:

- the network, Cloud SQL and the HAPI VM
- the images
- the `app` service and the `ingestion` job on Cloud Run

Three things are set up by hand, once: the project, a bucket for Pulumi's state, and the Gemini key. Below, replace `PROJECT` and `REGION` with your own values, for example `my-map` and `us-east1`.

**The team's stack is already set up.** To deploy to `ac215-map`, skip steps 2 and 3, and select the existing stack instead:

```bash
pulumi login gs://ac215-map-pulumi
cd infra && pulumi install && pulumi stack select dev
```

## You need

- **Tools:** gcloud, Pulumi, uv, and Docker with buildx.
  - Docker needs a few GB of free disk, because Pulumi builds the images on your machine.
- **A project:** a Google Cloud project with billing, where you have the Owner role.
- **A Gemini API key.**
- **The FHIR bundles in `data/raw/synthea-boston-v2`.** Either:
  - pull them: `docker compose run --rm -T dvc dvc pull data/raw/synthea-boston-v2`, which needs read access to the team's DVC bucket
  - or generate them with the `synthea-generator` service (see `../README.md`)

## 1. Sign in

```bash
gcloud auth login
gcloud auth application-default login            # Pulumi uses these credentials
gcloud config set project PROJECT
gcloud auth application-default set-quota-project PROJECT
```

## 2. Prepare the project (once)

```bash
gcloud services enable secretmanager.googleapis.com storage.googleapis.com
gcloud storage buckets create gs://PROJECT-pulumi --location=REGION
gcloud storage buckets update gs://PROJECT-pulumi --versioning
gcloud secrets create gemini-api-key --data-file=-
```

The last command reads the key from the terminal:

1. Paste the key.
2. Press Ctrl-D twice. Don't press Enter: a newline would become part of the key.

The secret must exist before `pulumi up`, because the stack gives `app` access to it.

## 3. Create a stack (once)

```bash
pulumi login gs://PROJECT-pulumi
cd infra
pulumi install
pulumi stack init NAME --secrets-provider passphrase
pulumi config set gcp:project PROJECT
pulumi config set gcp:region REGION
```

`NAME` is any name for your stack, for example `dev`.

**The passphrase encrypts the stack's secrets.** Pulumi asks for it on every run, or reads it from `PULUMI_CONFIG_PASSPHRASE`. A Cloud KMS key avoids the passphrase: pass `--secrets-provider gcpkms://projects/PROJECT/locations/REGION/keyRings/<ring>/cryptoKeys/<key>` instead.

**Optional settings:**

```bash
pulumi config set --path 'appInvokers[0]' user:someone@example.com   # may call the API
pulumi config set zone REGION-c                  # the HAPI VM's zone; the default is REGION-b
pulumi config set hapiMachineType e2-standard-2  # the default is e2-medium
```

## 4. Deploy

```bash
pulumi preview      # lists the changes; builds and pushes nothing
pulumi up
```

`pulumi up` builds the three images for amd64 and pushes them, then updates the rest. A failed build stops it before Cloud Run changes.

To redeploy, commit your change, then run `pulumi up` again. An image is rebuilt only when its code changes. `app` gets a new revision only when its image changes.

## 5. Load the data

```bash
gcloud storage rsync -r ../data/raw/synthea-boston-v2 gs://PROJECT-data-bundles/synthea-boston-v2
gcloud run jobs execute ingestion --region REGION --wait
```

## 6. Check it

`app` is IAM only, so every call carries your identity token. Project Owners may call it. Anyone else needs to be in `appInvokers`.

```bash
URL=$(pulumi stack output app_url)
TOKEN=$(gcloud auth print-identity-token)
curl -H "Authorization: Bearer $TOKEN" $URL/health

SESSION=$(curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"role": "patient", "patient_id": "bff9d9d5-ee3d-d852-9c67-36d8361a4a4a"}' \
  $URL/api/v1/auth/login | python3 -c 'import json, sys; print(json.load(sys.stdin)["token"])')
curl -H "Authorization: Bearer $TOKEN" -H "X-MAP-Session: $SESSION" -H 'Content-Type: application/json' \
  -d '{"messages": [{"role": "user", "content": "What is my latest LDL cholesterol?"}]}' \
  $URL/api/v1/me/ask
```

To use the Streamlit frontend with this backend, run a local proxy that adds your token, then start the frontend:

```bash
gcloud run services proxy app --region REGION --port 8081
API_BASE_URL=http://localhost:8081/api/v1 uv run --package map-frontend streamlit run frontend/src/app.py
```

Run the second command from the repo root, while the proxy runs.

## If something fails

| Symptom | Cause and fix |
| --- | --- |
| `pulumi up` fails on `app-reads-gemini-key` | The `gemini-api-key` secret is missing. Create it (step 2). |
| `pulumi up` fails because an API is not enabled | Enabling an API takes a minute to propagate. Wait, then rerun `pulumi up`. |
| The image build fails with `no space left on device` | Free Docker's disk, or give its VM a larger disk. |
| `curl` gets a 403 | Your account can't call `app`. Add it to `appInvokers`, then run `pulumi up`. |
| `/api/v1/auth/patients` is empty, or a question finds no records | The data isn't loaded yet (step 5). |
| `gcloud run services proxy` fails with `cloud-run-proxy binary not installed`, right after installing it | Run it again. On its first run, gcloud looks for the new binary on `PATH` only. |
| `pulumi preview` shows `app` or `ingestion` changing, with `image: [unknown]` | Expected when an image may have changed: the preview doesn't build images. `pulumi up` builds them; if the digest is unchanged, Cloud Run isn't updated. |

## Cost and tear down

The HAPI VM and Cloud SQL bill all the time, even when nobody calls the API. Cloud Run bills only while it serves requests.

To remove a whole deployment, the simplest way is to delete its project: `gcloud projects delete PROJECT`. `pulumi destroy` alone stops at two things:

- **Cloud SQL's deletion protection.** It is set at two levels in `src/database.py`, so turn both off first.
- **Non-empty buckets.** Empty them first.
