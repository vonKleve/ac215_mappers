"""MedlinePlus: general health information from MedlinePlus.gov, from a saved snapshot.

medlineplus_snapshot.json (next to this file) is built by medlineplus/build_snapshot.py from the
DVC snapshot data/medlineplus.dvc (dataset_v7): every English MedlinePlus health topic (NLM's
health topic file), plus the lab test, drug, genetics and NIH pages that MedlinePlus Connect
links to the codes in our datasets, and those code -> page links (Connect's, names matched for
conditions Connect misses, and reviewed fixes in medlineplus/page-overrides.csv). No network
calls: answers are reproducible, and NLM's updates arrive only with a new snapshot.

The tool takes a code from the record (SNOMED CT, LOINC, RxNorm, ICD-10-CM) or words, finds the
page(s) in that order:
1. the code's linked pages;
2. a record name: the words of a code's name in our data ("Essential hypertension (disorder)");
3. a page name: a topic's title, "also called" or see-also name, or another page's title;
4. the closest page names by shared words (the model sees the title it got, and other candidates).
and returns each page's title, text and a Markdown link to cite, e.g.
[High Blood Pressure (MedlinePlus)](https://medlineplus.gov/highbloodpressure.html).
Nothing here is about the patient: no patient data goes in or comes out.
"""
import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

SNAPSHOT_FILE = Path(__file__).with_name("medlineplus_snapshot.json")

MAIN_PAGE_CHARS = 4_000    # text of the best page
OTHER_PAGE_CHARS = 1_500   # text of each further page linked to the same code
PAGES_WITH_TEXT = 3        # pages whose text one answer carries
OTHER_TITLES = 4           # further candidates listed by title only
# Lab test page sections about the test visit, not about what the test means
SKIPPED_LAB_SECTIONS = ("what happens during", "will i need to do anything to prepare", "are there any risks")
# Which page comes first when several fit equally well
KIND_ORDER = {"health topic": 0, "lab test": 1, "genetics": 2, "drug": 3, "other site": 4}
KIND_LABEL = {
    "health topic": "MedlinePlus health topic",
    "lab test": "MedlinePlus lab test information",
    "genetics": "MedlinePlus Genetics",
    "drug": "MedlinePlus drug information (AHFS, American Society of Health-System Pharmacists)",
}

# How a code system may be written (FHIR system URI, or a short name) -> the snapshot's name for it
SYSTEMS = {
    "http://snomed.info/sct": "SNOMED CT", "snomed ct": "SNOMED CT", "snomed": "SNOMED CT", "sct": "SNOMED CT",
    "http://loinc.org": "LOINC", "loinc": "LOINC",
    "http://www.nlm.nih.gov/research/umls/rxnorm": "RxNorm", "rxnorm": "RxNorm",
    "http://hl7.org/fhir/sid/icd-10": "ICD-10-CM", "http://hl7.org/fhir/sid/icd-10-cm": "ICD-10-CM",
    "icd-10": "ICD-10-CM", "icd-10-cm": "ICD-10-CM", "icd10": "ICD-10-CM",
}
SYSTEM_ORDER = ("SNOMED CT", "LOINC", "RxNorm", "ICD-10-CM")
_CODE = re.compile(r"[A-Za-z]?\d[0-9A-Za-z.\-]*")   # 44054006, 4548-4, K02.9

HEADER = ("MedlinePlus.gov (U.S. National Library of Medicine), saved {date}: general health "
          "information, not about this patient. Say it is from MedlinePlus.gov, cite each page you use "
          "with its Markdown link, and keep facts about this patient cited to their records.")


# ---------- words ----------

_SEMANTIC_TAG = re.compile(r"\s*\([^()]*\)\s*$")   # SNOMED's "(disorder)", "(finding)", ...
_WORD = re.compile(r"[a-z0-9]+")
_FILLER = frozenset({"a", "about", "an", "and", "are", "can", "do", "does", "for", "has", "have", "how",
                     "i", "in", "is", "it", "me", "mean", "means", "medlineplus", "my", "of", "on", "or",
                     "the", "to", "was", "what", "with", "your"})
# Words too common to make a match on their own
_BROAD = frozenset({"acute", "blood", "cancer", "chronic", "disease", "disorder", "drug", "health", "high",
                    "infection", "injury", "level", "low", "medicine", "pain", "problem", "test", "type"})


def _stem(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("s") and not word.endswith(("ss", "us", "is")) and len(word) > 3:
        return word[:-1]
    return word


def words(text: str) -> frozenset[str]:
    """The words that matter in a name or a question, singular, without SNOMED's semantic tag."""
    return frozenset(_stem(w) for w in _WORD.findall(_SEMANTIC_TAG.sub("", text).lower()) if w not in _FILLER)


# ---------- the snapshot ----------

@dataclass(frozen=True)
class Page:
    url: str
    title: str
    kind: str          # health topic | lab test | drug | genetics | other site
    site: str          # MedlinePlus.gov, or the NIH site an "other site" page is on
    text: str          # plain text, "## " headings
    also_called: tuple[str, ...] = ()
    see_also: tuple[str, ...] = ()

    def names(self) -> tuple[str, ...]:
        return (self.title, *self.also_called, *self.see_also)


@dataclass(frozen=True)
class Snapshot:
    date: str                                # the health topic file's date
    pages: dict[str, Page]                   # URL -> page
    codes: dict[str, tuple[str, ...]]        # "<system>|<code>" -> page URLs, most specific first
    code_names: dict[str, str]               # "<system>|<code>" -> the code's name in our data
    by_record_name: dict[frozenset[str], tuple[str, ...]]   # a code name's words -> its codes
    by_page_name: tuple[tuple[frozenset[str], str], ...]    # (a page name's words, URL)


def load_snapshot(path: Path = SNAPSHOT_FILE) -> Snapshot:
    data = json.loads(path.read_text(encoding="utf-8"))
    pages = {url: Page(url, p["title"], p["kind"], p["site"], p["text"], tuple(p.get("also_called", ())),
                       tuple(p.get("see_also", ()))) for url, p in data["pages"].items()}
    codes = {key: tuple(link["pages"]) for key, link in data["codes"].items()}
    code_names = {key: link["name"] for key, link in data["codes"].items()}
    by_record_name: dict[frozenset[str], list[str]] = {}
    for key, name in code_names.items():
        if w := words(name):
            by_record_name.setdefault(w, []).append(key)
    by_page_name = tuple((w, url) for url, page in pages.items() for name in page.names() if (w := words(name)))
    date = re.search(r"\d{4}-\d{2}-\d{2}", data["meta"]["topics_file"])
    return Snapshot(date.group(0) if date else data["meta"]["topics_file"], pages, codes, code_names,
                    {w: tuple(keys) for w, keys in by_record_name.items()}, by_page_name)


@cache
def snapshot() -> Snapshot:
    return load_snapshot()


# ---------- finding pages ----------

def code_keys(term: str) -> list[str] | None:
    """The snapshot keys a code could have ("http://loinc.org|4548-4", "4548-4"), or None if the
    term isn't a code. A bare code may belong to several systems."""
    system, bar, code = term.strip().rpartition("|")
    code = code.strip()
    if not _CODE.fullmatch(code):
        return None
    if bar:
        name = SYSTEMS.get(system.strip().lower())
        return [f"{name}|{code}"] if name else [f"{s}|{code}" for s in SYSTEM_ORDER]
    return [f"{s}|{code}" for s in SYSTEM_ORDER]


def _ordered(urls) -> list[str]:
    return list(dict.fromkeys(urls))


def _best_first(snap: Snapshot, urls) -> list[str]:
    return sorted(_ordered(urls), key=lambda u: (KIND_ORDER.get(snap.pages[u].kind, 9), snap.pages[u].title))


@dataclass(frozen=True)
class Found:
    pages: list[str]          # page URLs whose text the answer carries, most specific first
    others: list[str]         # further candidates, listed by title
    how: str                  # for the model: how the pages were found
    found_by: str             # for telemetry: code | record name | page name | words | none


def find(term: str, snap: Snapshot) -> Found:
    term = term.strip()
    keys = code_keys(term)
    no_code = Found([], [], f"no page is linked to the code {term} (MAP's snapshot holds the codes in its "
                    "datasets). Call again with the condition's, test's or medicine's name", "none")
    if keys is not None:
        hits = [k for k in keys if k in snap.codes]
        if hits:
            described = "; ".join(f"{k.replace('|', ' ')} ({snap.code_names[k]})" for k in hits)
            return Found(_ordered(u for k in hits for u in snap.codes[k]), [], f"the code {described}", "code")
        if "|" in term:
            return no_code
        # A bare word can look like a code ("A1C", "B12"): go on with words

    wanted = words(term)
    if not wanted:
        return Found([], [], "no words to look up. Call again with a code or a name", "none")
    if named := snap.by_record_name.get(wanted):
        names = "; ".join(sorted({snap.code_names[k] for k in named}))
        return Found(_ordered(u for k in named for u in snap.codes[k]), [], f"the record name {names}",
                     "record name")

    exact = _best_first(snap, (url for w, url in snap.by_page_name if w == wanted))
    if exact:
        return Found(exact[:1], exact[1:1 + OTHER_TITLES], f"the page name {snap.pages[exact[0]].title}",
                     "page name")

    # Page names, and our codes' names (for their first page: "PHQ-9" is in a LOINC name only)
    candidates = [*snap.by_page_name,
                  *((w, snap.codes[k][0]) for w, keys in snap.by_record_name.items() for k in keys)]
    scores: dict[str, float] = {}
    for w, url in candidates:
        shared = w & wanted
        if any(s not in _BROAD and not s.isdigit() for s in shared):   # "9" or "blood" alone isn't a match
            scores[url] = max(scores.get(url, 0.0), len(shared) / len(w | wanted))
    if not scores:
        if keys is not None:
            return no_code
        return Found([], [], f"no MedlinePlus page whose name shares a word with '{term}'. Try other "
                     "words, e.g. the condition's common name", "none")
    ranked = sorted(scores, key=lambda u: (-scores[u], KIND_ORDER.get(snap.pages[u].kind, 9),
                                           snap.pages[u].title))
    return Found(ranked[:1], ranked[1:1 + OTHER_TITLES],
                 f"the closest page name to '{term}' (check that it fits)", "words")


# ---------- what the model reads ----------

def citation(page: Page) -> str:
    """The Markdown link MAP cites a page with: [<title> (MedlinePlus)](<URL>). A slash in a title
    gets spaces ("PT / INR"): "PT/INR" would read as a record citation (Type/id) to the chat's
    citation links and to the Tier 2 checker."""
    title = re.sub(r"\s*/\s*", " / ", page.title.replace("[", "(").replace("]", ")"))
    source = "MedlinePlus" if page.site == "MedlinePlus.gov" else page.site
    return f"[{title} ({source})]({page.url})"


def excerpt(page: Page, limit: int) -> str:
    """The page's text for the model: a lab test page without its test-visit sections, cut at a
    paragraph to the limit."""
    text = page.text
    if page.kind == "lab test":
        sections = re.split(r"\n\n(?=## )", text)
        text = "\n\n".join(s for s in sections
                           if not s.removeprefix("## ").lower().startswith(SKIPPED_LAB_SECTIONS))
    if len(text) <= limit:
        return text
    cut = text.rfind("\n\n", 0, limit)
    if cut < limit // 2:
        cut = text.rfind(" ", 0, limit)
    return text[:cut].rstrip() + "\n(Shortened: the rest is on the page.)"


def _label(page: Page) -> str:
    return KIND_LABEL.get(page.kind, f"from {page.site}, linked by MedlinePlus")


@dataclass(frozen=True)
class MedlinePlusResult:
    text: str          # what the model reads
    pages: int         # pages whose text it carries
    found_by: str      # code | record name | page name | words | none


def look_up(term: str, snap: Snapshot | None = None) -> MedlinePlusResult:
    """The answer of the look_up_medlineplus tool."""
    snap = snap or snapshot()
    found = find(term, snap)
    if not found.pages:
        return MedlinePlusResult(f"MedlinePlus (saved {snap.date}): {found.how}.", 0, found.found_by)
    lines = [HEADER.format(date=snap.date), f"Found by {found.how}."]
    shown = found.pages[:PAGES_WITH_TEXT]
    for i, url in enumerate(shown):
        page = snap.pages[url]
        lines += ["", f"{page.title} ({_label(page)})", f"Cite as: {citation(page)}"]
        if page.also_called:
            lines.append("Also called: " + ", ".join(page.also_called))
        lines.append(excerpt(page, MAIN_PAGE_CHARS if i == 0 else OTHER_PAGE_CHARS))
    more = found.pages[PAGES_WITH_TEXT:] + found.others
    if more:
        lines += ["", "Other pages that may fit (call again with the title to read one): "
                  + "; ".join(snap.pages[u].title for u in more) + "."]
    return MedlinePlusResult("\n".join(lines), len(shown), found.found_by)
