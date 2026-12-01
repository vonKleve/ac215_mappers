# Quick commands

- Local stack with monitoring (http://localhost:3000): `docker compose -f compose.yaml -f compose.observability.yaml up -d`
- Start proxy: `gcloud run services proxy app --region us-east1 --port 8090`
- Frontend URL (cloud), from `infra/`: `pulumi stack output frontend_url`
- Frontend dev server against cloud, from `frontend/` (http://localhost:5173): `API_UPSTREAM=http://localhost:8090 npm run dev`
- Admin password (cloud): `gcloud secrets versions access latest --secret=admin-password`
- Demo patients' password (cloud): `gcloud secrets versions access latest --secret=demo-patient-password`
- Feature flags (cloud), from `infra/`: `gcloud storage cat $(pulumi stack output feature_flags)` shows them; [feature-flags.md](feature-flags.md) switches one
- Frontend dev server against the local stack, from `frontend/`: `npm run dev`
- Evaluation pipeline run, from `infra/`: `pulumi stack output --json | uv run --project ../evaluation python -m map_evaluation.pipeline submit --stack-outputs - --wait`

