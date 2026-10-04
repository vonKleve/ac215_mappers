# ac215_mappers
Medical Assistant Project (MAP)

# Running Locally
You will need to have an instance of Postgres running as Docker container in either scenario.
## RAG: Without Docker
```uv run --env-file .env.local fastapi dev app/main.py```

## RAG: With Docker
```docker compose up -d```
```docker compose down -v```


# Debugging
## Logs
```docker compose logs rag-app```


# Miscelaneous
- http://localhost:8000/docs#/RAG/ask_rag_api_v1_rag_query_post

