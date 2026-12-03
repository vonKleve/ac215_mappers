# Tier 2 citation checks, done in code rather than by the judge.
#
# MAP cites records in square brackets, e.g. [Observation/bff9d9d5-...]. A citation is valid
# when that record is in this patient's FHIR bundle and ingestion loads it into MAP.
#
# MAP cites a MedlinePlus page (its look_up_medlineplus tool) with a Markdown link to the page, e.g.
# [High Blood Pressure (MedlinePlus)](https://medlineplus.gov/highbloodpressure.html). A link is
# valid when its page is in the snapshot the tool reads: backend/src/agent/medlineplus_snapshot.json,
# or $MEDLINEPLUS_SNAPSHOT (set in the evaluation image). Links are taken out before the Type/id
# scan, so a page title with a slash ("Encephalomyelitis/Chronic Fatigue") isn't read as a record.
import functools
import json
import os
import re
from collections.abc import Collection
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, computed_field

# Resource types ingestion leaves out (SKIP_TYPES in backend/src/ingestion/fhir_loader.py),
# so MAP never sees them and can't cite them
NOT_LOADED = frozenset({"Claim", "ExplanationOfBenefit", "Provenance"})

# The text inside one pair of square brackets
BRACKETS = re.compile(r"\[([^\[\]]+)\]")
# A FHIR reference: ResourceType/id (FHIR IDs are letters, digits, "-" and ".", up to 64)
REFERENCE = re.compile(r"\b([A-Z][A-Za-z]+)/([A-Za-z0-9.\-]{1,64})")
# A Markdown link: [text](URL)
LINK = re.compile(r"\[([^\[\]]+)\]\(\s*(https?://[^\s()]+)\s*\)")
MEDLINEPLUS_SNAPSHOT = Path(__file__).resolve().parents[3] / "backend/src/agent/medlineplus_snapshot.json"


class CitationScores(BaseModel):
    model_config = ConfigDict(frozen=True)

    cited: list[str]      # "Type/id" references, in answer order, without repeats
    invalid: list[str]    # cited, but not a record of this patient that MAP loads
    gold_cited: int       # gold IDs the answer cites with a valid citation
    gold_total: int       # gold IDs of the question
    pages_cited: list[str] = []     # URLs the answer links to (MedlinePlus pages), in order, without repeats
    pages_invalid: list[str] = []   # linked, but not a page in the MedlinePlus snapshot

    # Share of citations (records and pages) that are valid; None when the answer cites nothing
    @computed_field
    @property
    def validity(self) -> float | None:
        total = len(self.cited) + len(self.pages_cited)
        return (total - len(self.invalid) - len(self.pages_invalid)) / total if total else None

    # Share of gold IDs the answer cites; None when the question has no gold
    @computed_field
    @property
    def gold_recall(self) -> float | None:
        return self.gold_cited / self.gold_total if self.gold_total else None


# Every "Type/id" inside square brackets; one bracket may hold several, e.g. [Observation/a, Observation/b]
def citations(answer: str) -> list[str]:
    found = []
    for inside in BRACKETS.findall(LINK.sub("", answer)):
        for resource_type, resource_id in REFERENCE.findall(inside):
            reference = f"{resource_type}/{resource_id}"
            if reference not in found:
                found.append(reference)
    return found


# A page's URL as the snapshot keys it: https, without query (utm_ parameters), fragment or trailing slash
def canonical_url(url: str) -> str:
    parts = urlsplit(url.strip())
    return urlunsplit(("https", parts.netloc.lower(), parts.path.rstrip("/") or "/", "", ""))


# The URL of every Markdown link in the answer, in order, without repeats
def page_links(answer: str) -> list[str]:
    return list(dict.fromkeys(canonical_url(url) for _, url in LINK.findall(answer)))


# The MedlinePlus snapshot's pages by URL (title, kind, site, text), read once
@functools.cache
def medlineplus_pages(path: str | None = None) -> dict[str, dict]:
    snapshot = Path(path or os.environ.get("MEDLINEPLUS_SNAPSHOT") or MEDLINEPLUS_SNAPSHOT)
    return json.loads(snapshot.read_text(encoding="utf-8"))["pages"]


# The "Type/id" of every record in one patient's bundle that MAP loads
def record_ids(bundle_path: Path) -> frozenset[str]:
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    resources = (entry["resource"] for entry in bundle["entry"])
    return frozenset(f"{r['resourceType']}/{r['id']}" for r in resources if r["resourceType"] not in NOT_LOADED)


# Scores one answer: record holds the patient's "Type/id"s, gold_ids the question's bare gold IDs,
# pages the MedlinePlus page URLs (default: the snapshot's, read only when the answer links somewhere)
def score_citations(answer: str, record: frozenset[str], gold_ids: frozenset[str],
                    pages: Collection[str] | None = None) -> CitationScores:
    cited = citations(answer)
    invalid = [reference for reference in cited if reference not in record]
    # Gold IDs are bare, so compare the id part of each valid citation
    cited_ids = {reference.split("/", 1)[1] for reference in cited if reference in record}
    links = page_links(answer)
    if links and pages is None:
        pages = medlineplus_pages().keys()
    return CitationScores(cited=cited, invalid=invalid,
                          gold_cited=len(cited_ids & gold_ids), gold_total=len(gold_ids),
                          pages_cited=links, pages_invalid=[url for url in links if url not in (pages or ())])
