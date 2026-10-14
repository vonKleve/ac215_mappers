import os
import httpx
from pydantic_ai import Agent


map_agent = Agent(
    'google:gemini-3.1-flash-lite',
    instructions=(
        "Break down questions logically and provide general guidance. "
        "You are a personalized medical assistant aimed at facilitating access to patient's records and medical knowledge. "
        "You have access to HAPI (FHIR) database in the form of a tool. "
    ),
)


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
