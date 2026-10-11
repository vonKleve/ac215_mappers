import time

import httpx

from shared.fhir.client import FhirClient, FhirError

FHIR_JSON = "application/fhir+json"


class HapiFhirClient(FhirClient):
    def __init__(self, base_url: str, timeout_s: float = 600):
        # Long timeout: a large patient bundle can take a minute or more to commit.
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(timeout=timeout_s,
                                  headers={"Accept": FHIR_JSON, "Content-Type": FHIR_JSON})

    def wait_until_ready(self, timeout_s: float = 300) -> None:
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                if self._http.get(f"{self.base_url}/metadata", timeout=10).status_code == 200:
                    return
            except httpx.HTTPError:
                pass   # not up yet
            if time.monotonic() > deadline:
                raise TimeoutError(f"FHIR server at {self.base_url} not ready after {timeout_s:.0f}s")
            time.sleep(5)

    def transaction(self, bundle: dict) -> dict:
        resp = self._http.post(self.base_url, json=bundle)
        if resp.status_code >= 400:
            raise FhirError(f"HTTP {resp.status_code}: {_diagnostics(resp)}")
        return resp.json()

    def exists(self, resource_type: str, resource_id: str) -> bool:
        return self.read(resource_type, resource_id) is not None

    def read(self, resource_type: str, resource_id: str) -> dict | None:
        resp = self._http.get(f"{self.base_url}/{resource_type}/{resource_id}")
        if resp.status_code in (404, 410):     # 410 = deleted
            return None
        if resp.status_code >= 400:
            raise FhirError(f"HTTP {resp.status_code}: {_diagnostics(resp)}")
        return resp.json()

    def count(self, resource_type: str) -> int:
        resp = self._http.get(f"{self.base_url}/{resource_type}", params={"_summary": "count"})
        if resp.status_code >= 400:
            raise FhirError(f"HTTP {resp.status_code}: {_diagnostics(resp)}")
        return int(resp.json().get("total", 0))


def _diagnostics(resp: httpx.Response, max_len: int = 500) -> str:
    """Pull the human-readable error out of a FHIR OperationOutcome, if there is one."""
    try:
        issues = resp.json().get("issue", [])
        text = "; ".join(i.get("diagnostics", "") for i in issues if i.get("diagnostics"))
    except ValueError:
        text = ""
    return (text or resp.text)[:max_len]
