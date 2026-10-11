# ac215_mappers
Medical Assistant Project (MAP)

---

## Technical Stack & Architecture

* **Backend Engine:** FastAPI (Python 3.14) managed with [`uv`](https://astral.sh/uv)
* **Clinical Record Store:** HAPI FHIR JPA Server (HL7 FHIR R4 standard)
* **Database & Vector Store:** PostgreSQL 18 with `pgvector`
* **Workflow Engine:** (???) LangGraph / Deterministic domain orchestration
* **Containerization:** Multi-stage Docker & Docker Compose

---

## Directory Structure

```text
ac215_mappers/
├── .devcontainer/         # VS Code Remote Development container specs
├── app/                   # FastAPI routing, API endpoints, and middleware
├── domains/               # Self-contained Domain-Driven Design (DDD) modules
│   ├── explainer/         # Plain-language clinical explanation generators
│   ├── health_math/       # Deterministic medical calculators & clinical rules
│   ├── planner/           # Task decomposition & agentic execution planning
│   ├── retrieval/         # Vector search & RAG embedding query pipelines
│   ├── summariser/        # EHR chart & longitudinal summary generators
│   └── verification/      # Veracity circuit-breaker & source NLI checkers
├── engine/                # LangGraph state graph and workflow execution engine
├── ingestion/             # EHR data ingestion & Synthea bundle parsers
├── scripts/               # DB initialization (`init-multiple-dbs.sh`) and tool scripts
├── shared/                # Core primitives, shared schemas, and base utilities
├── tests/                 # Unit and integration test suites
├── compose.yaml           # Multi-container orchestrator (Postgres, HAPI FHIR, RAG app)
├── Dockerfile             # Fast, multi-stage Python runtime image
├── pyproject.toml         # Dependency declarations & tool configuration
└── uv.lock                # Deterministic dependency lockfile
```

---

## Installation
### Prerequisites
Before starting, ensure you have installed:
* [Git](https://git-scm.com/)
* [Docker Desktop](https://www.docker.com/products/docker-desktop/) or OrbStack
* [uv](https://astral.sh/uv) *(only required for local non-Docker development)*

### Setting Up
This will pull the git repo:
```
git clone https://github.com/vonKleve/ac215_mappers.git
cd ac215_mappers
```

### Running Locally

Run these in the Terminal/Console to mount the infra:
```
docker compose up -d
```
Open Swagger: http://localhost:8000/docs  
Open ReDoc: http://localhost:8000/redoc  
Open HAPI FHIR: http://localhost:8080/fhir/swagger-ui/  

**DONE!**

### Loading data

```
docker compose exec rag-app python -m ingestion download-coherent
docker compose exec rag-app python -m ingestion all
```
Commands and the data contract (chunk format, IDs, how to query HAPI and pgvector): [ingestion/README.md](ingestion/README.md).  
What the dataset is and its quirks: [docs/DATA.md](docs/DATA.md).

---

## Coding Practices
This project adheres to Domain-Driven Design (DDD) and Hexagonal Architecture principles:
- Explicit Entrypoints: Each sub-domain inside domains/ must define concise entrypoint classes exposing its core functionality. Keep the surface area of entrypoints minimal.
- Interface First (ABC): Entrypoints must inherit from Python's abc.ABC. Define the abstract contract first before implementing real logic in concrete adapters.
- Decoupled External Calls: Always consume interfaces when interacting across domain boundaries or querying external stores (e.g., FHIR, Postgres, LLM providers).

---

## Cleaning Up Locally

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

