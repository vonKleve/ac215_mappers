from domains.retrieval.interfaces import DraftAnswerer
from domains.retrieval.models import EvidenceItem


class ExtractiveDraftAnswerer(DraftAnswerer):
    def answer(self, prompt: str, evidence: list[EvidenceItem]) -> str:
        lines = ["Based on the indexed record:"]
        lines.extend(f"- {item.text} [{item.evidence_id}]" for item in evidence)
        return "\n".join(lines)
