# Tier 2 citation checks, done in code rather than by the judge.
#
# MAP cites records in square brackets, e.g. [Observation/bff9d9d5-...]. A citation is valid
# when that record is in this patient's FHIR bundle and ingestion loads it into MAP.
import json
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, computed_field

# Resource types ingestion leaves out (SKIP_TYPES in backend/src/ingestion/fhir_loader.py),
# so MAP never sees them and can't cite them
NOT_LOADED = frozenset({"Claim", "ExplanationOfBenefit", "Provenance"})

# The text inside one pair of square brackets
BRACKETS = re.compile(r"\[([^\[\]]+)\]")
# A FHIR reference: ResourceType/id (FHIR IDs are letters, digits, "-" and ".", up to 64)
REFERENCE = re.compile(r"\b([A-Z][A-Za-z]+)/([A-Za-z0-9.\-]{1,64})")


class CitationScores(BaseModel):
    model_config = ConfigDict(frozen=True)

    cited: list[str]      # "Type/id" references, in answer order, without repeats
    invalid: list[str]    # cited, but not a record of this patient that MAP loads
    gold_cited: int       # gold IDs the answer cites with a valid citation
    gold_total: int       # gold IDs of the question

    # Share of citations that are valid; None when the answer cites nothing
    @computed_field
    @property
    def validity(self) -> float | None:
        return (len(self.cited) - len(self.invalid)) / len(self.cited) if self.cited else None

    # Share of gold IDs the answer cites; None when the question has no gold
    @computed_field
    @property
    def gold_recall(self) -> float | None:
        return self.gold_cited / self.gold_total if self.gold_total else None


# Every "Type/id" inside square brackets; one bracket may hold several, e.g. [Observation/a, Observation/b]
def citations(answer: str) -> list[str]:
    found = []
    for inside in BRACKETS.findall(answer):
        for resource_type, resource_id in REFERENCE.findall(inside):
            reference = f"{resource_type}/{resource_id}"
            if reference not in found:
                found.append(reference)
    return found


# The "Type/id" of every record in one patient's bundle that MAP loads
def record_ids(bundle_path: Path) -> frozenset[str]:
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    resources = (entry["resource"] for entry in bundle["entry"])
    return frozenset(f"{r['resourceType']}/{r['id']}" for r in resources if r["resourceType"] not in NOT_LOADED)


# Scores one answer: record holds the patient's "Type/id"s, gold_ids the question's bare gold IDs
def score_citations(answer: str, record: frozenset[str], gold_ids: frozenset[str]) -> CitationScores:
    cited = citations(answer)
    invalid = [reference for reference in cited if reference not in record]
    # Gold IDs are bare, so compare the id part of each valid citation
    cited_ids = {reference.split("/", 1)[1] for reference in cited if reference in record}
    return CitationScores(cited=cited, invalid=invalid,
                          gold_cited=len(cited_ids & gold_ids), gold_total=len(gold_ids))
