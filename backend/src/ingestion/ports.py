"""Ports of the ingestion component: what it needs from the outside world."""
from abc import ABC, abstractmethod


class FhirError(RuntimeError):
    """The FHIR server rejected a request. The message carries its diagnostics."""


class FhirClient(ABC):
    """What MAP needs from a FHIR server (HAPI today). Grows as other domains need more."""

    @abstractmethod
    def wait_until_ready(self, timeout_s: float = 300) -> None:
        """Block until the server answers, or raise TimeoutError."""

    @abstractmethod
    def transaction(self, bundle: dict) -> dict:
        """Submit a transaction Bundle; return the transaction-response Bundle."""

    @abstractmethod
    def exists(self, resource_type: str, resource_id: str) -> bool: ...

    @abstractmethod
    def read(self, resource_type: str, resource_id: str) -> dict | None:
        """One resource, or None if it doesn't exist."""

    @abstractmethod
    def count(self, resource_type: str) -> int: ...
