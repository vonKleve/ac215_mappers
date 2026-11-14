# Quick commands

- Local stack with monitoring (http://localhost:3000): `docker compose -f compose.yaml -f compose.observability.yaml up -d`
- Start proxy: `gcloud run services proxy app --region us-east1 --port 8090`
- Frontend against cloud: `API_BASE_URL=http://localhost:8090/api/v1 uv run --package map-frontend streamlit run frontend/src/app.py`
- Evaluation pipeline run, from `infra/`: `pulumi stack output --json | uv run --project ../evaluation python -m map_evaluation.pipeline submit --stack-outputs - --wait`

