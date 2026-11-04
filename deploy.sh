#!/usr/bin/env bash
# Deploys the current commit to Cloud Run: builds and pushes the app and ingestion images,
# deploys the "app" service, and creates or updates the "ingestion" job. Every cloud value
# comes from the infra stack (infra/, Pulumi), so run `pulumi up` there first.
#
#   ./deploy.sh                 # STACK=dev by default
#
# Safe to rerun: `gcloud run deploy` and `gcloud run jobs deploy` create or update, and each
# run sets the whole configuration. It does not run the job; load the data with
#   gcloud run jobs execute ingestion --region <region> --wait

# shellcheck disable=SC2154  # the stack outputs are set by eval, checked below
set -euo pipefail
cd "$(dirname "$0")"

STACK=${STACK:-dev}

for tool in git docker gcloud pulumi; do
  command -v "$tool" >/dev/null || { echo "deploy.sh: $tool is not installed" >&2; exit 1; }
done
# The image tag is the commit, so it must match the code
if [[ -n "$(git status --porcelain)" ]]; then
  echo "deploy.sh: commit or stash your changes first" >&2
  exit 1
fi
TAG=$(git rev-parse --short HEAD)

# ---------- the infra stack ----------

# Sets registry, network, subnet, app_service_account, fhir_server_url, ... (one per export)
eval "$(pulumi -C infra stack output --shell --stack "$STACK")"
for name in registry network subnet app_service_account ingestion_service_account \
            data_bundles_bucket fhir_server_url; do
  [[ -n "${!name:-}" ]] || { echo "deploy.sh: stack $STACK has no output $name; run pulumi up in infra/" >&2; exit 1; }
done
PROJECT=$(pulumi -C infra config get gcp:project --stack "$STACK")
REGION=$(pulumi -C infra config get gcp:region --stack "$STACK")

# ---------- images ----------

# A token instead of `gcloud auth configure-docker`, so no Docker credential helper is needed
gcloud auth print-access-token | docker login -u oauth2accesstoken --password-stdin "https://${registry%%/*}"
for target in app ingestion; do
  docker buildx build --platform linux/amd64 -f backend/Dockerfile --target "$target" \
    -t "$registry/$target:$TAG" --push .
done

# ---------- settings ----------

# gcloud takes --env-vars-file or --set-env-vars, not both, so FHIR_SERVER_URL (the HAPI VM's
# private IP) goes into a copy of each file
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
for name in app ingestion; do
  { cat "deploy/$name.env.yaml"; printf '\nFHIR_SERVER_URL: "%s"\n' "$fhir_server_url"; } > "$TMP/$name.env.yaml"
done

# Direct VPC egress: HAPI and Cloud SQL are reached over private IPs, the rest (Gemini) as usual
COMMON=(--project "$PROJECT" --region "$REGION" --quiet
        --network "$network" --subnet "$subnet" --vpc-egress private-ranges-only)

# ---------- the app service ----------

gcloud run deploy app "${COMMON[@]}" \
  --image "$registry/app:$TAG" \
  --port 8000 \
  --service-account "$app_service_account" \
  --set-secrets DATABASE_URL=database-url:latest,GEMINI_API_KEY=gemini-api-key:latest,SESSION_SECRET=session-secret:latest \
  --env-vars-file "$TMP/app.env.yaml" \
  --no-allow-unauthenticated \
  --max-instances 2 \
  --memory 1Gi \
  --startup-probe httpGet.path=/health,httpGet.port=8000,periodSeconds=5,failureThreshold=12

# ---------- the ingestion job ----------

# The demo load, as the ingestion service in compose.yaml (keep the two in sync): 5 of the
# 20 patients of synthea-boston-v2, as dataset synthea-boston-v2-demo (RAG_DATASET_ID of app)
INGEST_ARGS=(
  -m cli.ingest all
  --fhir-dir data/raw/synthea-boston-v2/fhir
  --dataset synthea-boston-v2-demo
  --patients
  bff9d9d5-ee3d-d852-9c67-36d8361a4a4a   # Rosario Ortiz: lab trends (LDL, HbA1c), hypertension
  ba419d35-0dfe-8af7-347c-eebf02485a56   # Corie Greenholt: several chronic conditions
  aee7bbe1-0c45-c028-1e62-1f4cdb30c273   # Antonia Garibay: a child, no cholesterol results
  c86c400e-ff88-a1e3-2e23-caa4d8311f47   # Herschel Greenfelder: the thinnest record
  35b353dd-402b-571a-d67a-af0a104d0854   # Karina Runolfsson: emphysema, inhalers
)

# The bundles bucket is mounted read-only at data/raw; the job writes data/processed in
# memory, which counts against --memory. A failed run is rerun by hand: it skips what is done
gcloud run jobs deploy ingestion "${COMMON[@]}" \
  --image "$registry/ingestion:$TAG" \
  --service-account "$ingestion_service_account" \
  --set-secrets DATABASE_URL=database-url:latest \
  --env-vars-file "$TMP/ingestion.env.yaml" \
  --clear-volumes --add-volume "name=bundles,type=cloud-storage,bucket=$data_bundles_bucket,readonly=true" \
  --clear-volume-mounts --add-volume-mount volume=bundles,mount-path=/app/data/raw \
  --command python \
  --args="$(IFS=,; echo "${INGEST_ARGS[*]}")" \
  --task-timeout 1h \
  --max-retries 0 \
  --cpu 2 \
  --memory 2Gi

URL=$(gcloud run services describe app --project "$PROJECT" --region "$REGION" --format 'value(status.url)')
cat <<EOF

Deployed $TAG
  app:        $URL
  load data:  gcloud run jobs execute ingestion --region $REGION --wait
  check:      curl -H "Authorization: Bearer \$(gcloud auth print-identity-token)" $URL/health
EOF
