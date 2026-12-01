# Quick commands

- Local stack with monitoring (http://localhost:3000): `docker compose -f compose.yaml -f compose.observability.yaml up -d`
- Start proxy: `gcloud run services proxy app --region us-east1 --port 8090`
- Frontend against cloud, from `frontend/` (http://localhost:5173): `API_UPSTREAM=http://localhost:8090 npm run dev`
- Admin password (cloud): `gcloud secrets versions access latest --secret=admin-password`
- Demo patients' password (cloud): `gcloud secrets versions access latest --secret=demo-patient-password`
- Frontend dev server against the local stack, from `frontend/`: `npm run dev`
- Evaluation pipeline run, from `infra/`: `pulumi stack output --json | uv run --project ../evaluation python -m map_evaluation.pipeline submit --stack-outputs - --wait`

