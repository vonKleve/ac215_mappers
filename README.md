# ac215_mappers
Medical Assistant Project (MAP)

# RAG
## Architecture
* **API Framework:** FastAPI (Python 3.14)
* **Database & Vector Store:** PostgreSQL 18 with `pgvector`
* **Dependency Management:** `uv`
* **Containerization:** Multi-stage Docker + Docker Compose

## Running Locally
Run these in the Terminal/Console to mount the infra:
```
docker compose up -d
```
Open Swagger: http://localhost:8000/docs
Open ReDoc: http://localhost:8000/redoc

**DONE!**

Unmounting the infra (either/or):
```
docker compose down
docker compose down -v  # will clean up the volumes too
```

Rebulding (either/or):
```
docker compose up --build -d
docker compose build 
```

Running something in particular:
```
docker compose up rag-app
docker compose up rag-app --build -d
```

Logs: 
```
docker compose logs rag-app
```

(Legacy) Without Docker:
```
uv run --env-file .env.local fastapi dev app/main.py
```

