import time
from collections.abc import Mapping
from urllib.parse import urlsplit, urlunsplit

import httpx

from ingestion.ports import FhirClient, FhirError

FHIR_JSON = "application/fhir+json"


class HapiFhirClient(FhirClient):
    def __init__(self, base_url: str, timeout_s: float = 600,
                 transport: httpx.BaseTransport | None = None):
        # Long default timeout: a large patient bundle can take a minute or more to commit.
        # `transport` lets tests answer requests without a server (httpx.MockTransport).
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(timeout=timeout_s, transport=transport,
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

    def update(self, resource_type: str, resource_id: str, resource: dict) -> dict:
        """Create or replace one resource under an ID we chose (PUT). Returns what HAPI stored."""
        try:
            resp = self._http.put(f"{self.base_url}/{resource_type}/{resource_id}", json=resource)
        except httpx.HTTPError as error:
            raise FhirError(f"cannot reach the FHIR server at {self.base_url}: {error!r}") from error
        if resp.status_code >= 400:
            raise FhirError(f"HTTP {resp.status_code}: {_diagnostics(resp)}")
        return _json(resp)

    def exists(self, resource_type: str, resource_id: str) -> bool:
        return self.read(resource_type, resource_id) is not None

    def read(self, resource_type: str, resource_id: str) -> dict | None:
        resp = self._get(f"{self.base_url}/{resource_type}/{resource_id}")
        if resp.status_code in (404, 410):     # 410 = deleted
            return None
        if resp.status_code >= 400:
            raise FhirError(f"HTTP {resp.status_code}: {_diagnostics(resp)}")
        return _json(resp)

    def count(self, resource_type: str) -> int:
        resp = self._http.get(f"{self.base_url}/{resource_type}", params={"_summary": "count"})
        if resp.status_code >= 400:
            raise FhirError(f"HTTP {resp.status_code}: {_diagnostics(resp)}")
        return int(resp.json().get("total", 0))

    def search(self, resource_type: str, params: Mapping[str, str | int], fresh: bool = False) -> dict:
        """The first page of a search, as a searchset Bundle. next_page() fetches the others.

        HAPI reuses the result of an identical search for a minute by default, so a resource
        written since may be missing; fresh=True asks it to search again (Cache-Control: no-cache).
        """
        headers = {"Cache-Control": "no-cache"} if fresh else None
        return self._get_bundle(f"{self.base_url}/{resource_type}", params, headers)

    def next_page(self, bundle: dict) -> dict | None:
        """The page after `bundle` (a search result), or None when `bundle` is the last page."""
        url = next((link.get("url") for link in bundle.get("link", [])
                    if link.get("relation") == "next"), None)
        return self._get_bundle(self._on_base_host(url)) if url else None

    def _get_bundle(self, url: str, params: Mapping[str, str | int] | None = None,
                    headers: Mapping[str, str] | None = None) -> dict:
        resp = self._get(url, params, headers)
        if resp.status_code != 200:
            raise FhirError(f"HTTP {resp.status_code}: {_diagnostics(resp)}")
        return _json(resp)

    def _get(self, url: str, params: Mapping[str, str | int] | None = None,
             headers: Mapping[str, str] | None = None) -> httpx.Response:
        """A GET that reports an unreachable server as a FhirError, as it does an error status."""
        try:
            return self._http.get(url, params=params, headers=headers)
        except httpx.HTTPError as error:
            raise FhirError(f"cannot reach the FHIR server at {self.base_url}: {error!r}") from error

    def _on_base_host(self, url: str) -> str:
        # HAPI writes paging links with the scheme and host it thinks it has, which behind a
        # proxy may not be the address we reach it at. Keep only their path and query.
        base = urlsplit(self.base_url)
        return urlunsplit(urlsplit(url)._replace(scheme=base.scheme, netloc=base.netloc))


def _json(resp: httpx.Response) -> dict:
    try:
        return resp.json()
    except ValueError as error:   # e.g. a proxy's HTML error page
        raise FhirError(f"HTTP {resp.status_code}, not a FHIR response: {resp.text[:200]}") from error


def _diagnostics(resp: httpx.Response, max_len: int = 500) -> str:
    """Pull the human-readable error out of a FHIR OperationOutcome, if there is one."""
    try:
        issues = resp.json().get("issue", [])
        text = "; ".join(i.get("diagnostics", "") for i in issues if i.get("diagnostics"))
    except ValueError:
        text = ""
    return (text or resp.text)[:max_len]
