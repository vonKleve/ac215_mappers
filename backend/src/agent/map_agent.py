import os
from functools import cache

import httpx

import psycopg
from pydantic_ai import Agent
from google import genai
from google.genai import types


map_agent = Agent(
    'google:gemini-3.1-flash-lite',
    instructions=(
        "Break down questions logically and provide general guidance. "
        "You are a personalized medical assistant aimed at facilitating access to patient's records and medical knowledge. "
        "You have access to HAPI (FHIR) database in the form of a tool. "
        "You have access to Postgres 'ehr_db' database 'documents' table which contains vectorized documents. "
    ),
    # Resolve the Gemini model on first run, not at import, so the app and its
    # tests can start without GOOGLE_API_KEY
    defer_model_check=True,
)


@cache
def _embedding_client() -> genai.Client:
    """Google GenAI client for query embeddings, created on first use."""
    return genai.Client()


@map_agent.tool_plain
async def query_hapi_fhir(resource_type: str, search_params: str = "") -> str:
    """Query the HAPI FHIR server for clinical resources (e.g., Patient, Observation).
    
    Args:
        resource_type: The FHIR resource type (e.g., 'Patient', 'Observation', 'Condition').
        search_params: Optional URL query parameters (e.g., 'name=Smith' or 'patient=123').
    """
    fhir_base_url = os.getenv("FHIR_SERVER_URL", None)
    if fhir_base_url is None:
        raise Exception("FHIR_SERVER_URL not provided.")
    
    url = f"{fhir_base_url}/{resource_type}"
    if search_params:
        url += f"?{search_params}"

    headers = {"Accept": "application/fhir+json"}

    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(url, headers=headers, timeout=10.0)
            if response.status_code == 200:
                return response.text
            else:
                return f"FHIR Server Error: Status {response.status_code} - {response.text}"
        except Exception as e:
            return f"Connection Error to HAPI FHIR: {str(e)}"


@map_agent.tool_plain
async def search_vector_documents(query: str) -> str:
    """
    Search internal documents and knowledge base using vector similarity.
    
    Args:
        query: The semantic search query or question to look up in the document store.
    """
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        return "Error: DATABASE_URL is not configured."

    try:
        response = _embedding_client().models.embed_content(
                model="gemini-embedding-001",
                contents=query,
                config=types.EmbedContentConfig(output_dimensionality=768)
            )
        if response.embeddings == None:
            return "Error: response embeddings is None."
        query_embedding = response.embeddings[0].values

        sql = """
                SELECT id::text, title, content, (embedding <=> %s::vector) as distance
                FROM documents
                ORDER BY distance ASC
                LIMIT 3;
            """
        with psycopg.connect(db_url) as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, (query_embedding,))
                    rows = cur.fetchall()
                    
                    if not rows:
                        return f"No relevant documents found for: '{query}'"
                    
                    results = [
                        {
                            "id": row[0],
                            "title": row[1],
                            "content": row[2],
                            "similarity_distance": float(row[3])
                        } 
                        for row in rows
                    ]
                    return str(results)
    except Exception as e:
        return f"Local Vector Search Error: {str(e)}"
    