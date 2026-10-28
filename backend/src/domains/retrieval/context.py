from domains.retrieval.models import EvidenceItem


class ContextBuilder:
    def __init__(self, max_characters: int) -> None:
        if max_characters <= 0:
            raise ValueError("max_characters must be positive")
        self._max_characters = max_characters

    @property
    def max_characters(self) -> int:
        return self._max_characters

    def build(self, evidence: list[EvidenceItem]) -> list[EvidenceItem]:
        selected: list[EvidenceItem] = []
        seen_chunk_ids: set[str] = set()
        used_characters = 0

        for item in evidence:
            if item.chunk_id in seen_chunk_ids:
                continue
            if used_characters + len(item.text) > self._max_characters:
                # Skip just this item: a long one (e.g. a lab history with 100 readings)
                # must not hide the smaller, lower-ranked items after it
                continue
            selected.append(item)
            seen_chunk_ids.add(item.chunk_id)
            used_characters += len(item.text)

        return selected
