import psycopg
from pydantic import BaseModel


class QueryResult(BaseModel):
    answer: str
    sources: list[str]


class RAGEngine:
    def __init__(self, db_url: str):
        self.db_url = db_url

    def query(self, prompt: str, patient_id: str | None = None) -> QueryResult:
        """
        Minimal pipeline mock:
        1. Query pgvector for relevant context (using patient_id filter if present)
        2. Pass context to LLM / mock response
        """
        try:
            with psycopg.connect(self.db_url) as conn, conn.cursor() as cur:
                # Dummy vector query execution to verify vector extension works
                cur.execute("SELECT '[1.0, 2.0, 3.0]'::vector;")
                _ = cur.fetchone()
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"Failed to query database vector extension: {e}")

        # Basic stub response until embedding & LLM models are integrated
        return QueryResult(
            answer=f"Processed query: '{prompt}'"
            + (f" for patient {patient_id}" if patient_id else ""),
            sources=["note_01.txt"],
        )
