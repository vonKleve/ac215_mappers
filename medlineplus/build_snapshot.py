"""Build the MedlinePlus tool's file from the DVC snapshot in data/medlineplus/.

Step 2 of the MedlinePlus tool. Reads the two parts of the snapshot (versioned with DVC as
data/medlineplus.dvc):
  - mplus_topics_<date>.xml: NLM's health topic file (every English topic: title, URL, "also
    called" names, full summary);
  - connect-<date>/: one MedlinePlus Connect answer per code in our datasets (connect_probe.py),
    which links each code to its pages and carries the text of lab test, drug and genetics pages
    (those aren't in the topic file).
and writes backend/src/agent/medlineplus_snapshot.json, the file the agent's tool reads (committed,
so the app image, CI and Cloud Run all have it):
  meta   the snapshot's files and dates, and counts
  pages  URL (without tracking parameters) -> title, kind, site, plain text with "## " headings,
         "also called" names; every English health topic plus each page Connect returned
  codes  "<system>|<code>" -> the code's name and pages, and how they were found: "connect";
         "name" (a condition Connect misses, matched by its name to a topic title or "also called"
         name; see match_name); or "override" (medlineplus/page-overrides.csv, reviewed by hand)
Pages from other sites (NIH institutes) without text are left out; lab test pages lose their
reference list. Standard library only; deterministic (same snapshot, same file). From the repo root:

    uv run --no-project --python 3.14 medlineplus/build_snapshot.py

A report (coverage per code type, every name match, the remaining misses) goes to
data/processed/medlineplus/build-report.md.
"""

import argparse
import csv
import html
import json
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

REPO = Path(__file__).resolve().parents[1]
SNAPSHOT = REPO / "data" / "medlineplus"
OUTPUT = REPO / "backend" / "src" / "agent" / "medlineplus_snapshot.json"
REPORT = REPO / "data" / "processed" / "medlineplus" / "build-report.md"
# Reviewed code -> page fixes, applied last: a wrong name match (no page, or the right one), a more
# specific page, or a common miss with a page that clearly fits
OVERRIDES = Path(__file__).with_name("page-overrides.csv")
ATOM = "{http://www.w3.org/2005/Atom}"
CONDITION_KINDS = ("condition", "condition-icd10")  # health conditions; name matching is for these


# --- Text ------------------------------------------------------------------------------------------

class _Text(HTMLParser):
    """HTML -> plain text: paragraphs, "- " list items, "## " headings; link text kept, URLs dropped."""

    HEADINGS = frozenset({"h1", "h2", "h3", "h4"})
    BLOCKS = frozenset({"p", "div", "ul", "ol", "table", "tr", "section"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in self.HEADINGS:
            self.parts.append("\n\n## ")
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag == "br":
            self.parts.append("\n")
        elif tag in self.BLOCKS:
            self.parts.append("\n\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.HEADINGS or tag in self.BLOCKS:
            self.parts.append("\n\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def plain_text(markup: str) -> str:
    parser = _Text()
    parser.feed(markup)
    parser.close()
    lines = [re.sub(r"[ \t\r\f\v\xa0]+", " ", line).strip() for line in "".join(parser.parts).split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
    return re.sub(r"(?m)^(- .*)\n\n(?=- )", r"\1\n", text).strip()  # list items on consecutive lines


def without_references(text: str) -> str:
    """A lab test page ends with its bibliography ("## References"): not for the agent."""
    return re.split(r"\n*^## References\s*$", text, maxsplit=1, flags=re.MULTILINE)[0].strip()


# --- Pages -----------------------------------------------------------------------------------------

def canonical(url: str) -> str:
    """The page's URL without tracking parameters (utm_*) or a trailing slash."""
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/") or "/"
    return urlunsplit(("https", parts.netloc.lower(), path, "", ""))


def page_kind(url: str) -> str:
    parts = urlsplit(url)
    if parts.netloc != "medlineplus.gov":
        return "other site"
    for prefix, kind in (("/lab-tests/", "lab test"), ("/druginfo/meds/", "drug"),
                         ("/druginfo/natural/", "herb or supplement"), ("/genetics/", "genetics"),
                         ("/ency/", "encyclopedia")):
        if parts.path.startswith(prefix):
            return kind
    return "health topic" if re.fullmatch(r"/[a-z0-9-]+\.html", parts.path) else "other MedlinePlus"


def site_name(url: str) -> str:
    host = urlsplit(url).netloc
    return "MedlinePlus.gov" if host == "medlineplus.gov" else host.removeprefix("www.")


def read_topics(path: Path) -> tuple[dict[str, dict], str]:
    """English health topics -> pages, and the file's generation date."""
    root = ET.parse(path).getroot()
    pages = {}
    for topic in root.findall("health-topic"):
        if topic.get("language") != "English":
            continue
        url = canonical(topic.get("url", ""))
        institute = topic.find("primary-institute")
        pages[url] = {
            "title": topic.get("title", "").strip(),
            "kind": "health topic",
            "site": "MedlinePlus.gov",
            "topic_id": topic.get("id"),
            "also_called": sorted({(a.text or "").strip() for a in topic.findall("also-called")} - {""}),
            "see_also": sorted({(s.text or "").strip() for s in topic.findall("see-reference")} - {""}),
            "institute": (institute.text or "").strip() if institute is not None else "",
            "text": plain_text(topic.findtext("full-summary") or ""),
            "source": path.name,
        }
    return pages, root.get("date-generated", "")


def read_connect(folder: Path) -> tuple[list[dict], dict[tuple[str, str], list[dict]]]:
    """codes.json, and (system, code) -> the pages Connect returned for it, in its order."""
    codes = json.loads((folder / "codes.json").read_text(encoding="utf-8"))
    answers: dict[tuple[str, str], list[dict]] = {}
    with (folder / "responses.jsonl").open(encoding="utf-8") as lines:
        for line in lines:
            record = json.loads(line)
            found = []
            for entry in ET.fromstring(record["body"]).findall(ATOM + "entry"):
                href = next((a.get("href") for a in entry.findall(ATOM + "link") if a.get("href")), "")
                if href:
                    found.append({"url": canonical(href), "title": (entry.findtext(ATOM + "title") or "").strip(),
                                  "html": html.unescape(entry.findtext(ATOM + "summary") or "")})
            answers[(record["system"], record["code"])] = found
    return codes, answers


# --- Name matching (a condition Connect misses) ------------------------------------------------------

STOP = {"a", "an", "and", "at", "by", "caused", "due", "for", "from", "in", "of", "on", "or", "the",
        "to", "with", "without", "nos", "disorder", "finding", "situation", "morphologic", "abnormality"}
# One-word names too broad to stand for a condition on their own
BROAD = {"pain", "injury", "wound", "infection", "disease", "health", "test", "history", "cancer",
         "tumor", "surgery", "care", "symptom", "abnormal", "problem", "syndrome", "acute", "chronic",
         "drug", "medicine"}
IRREGULAR = {"teeth": "tooth", "feet": "foot", "children": "child", "women": "woman", "men": "man"}


def words(name: str) -> tuple[str, ...]:
    name = re.sub(r"\([^()]*\)\s*$", "", name.lower())  # SNOMED's semantic tag: "(disorder)"
    name = re.split(r"\bwithout\b", name)[0]  # "fracture ... without spinal cord injury": not about the cord
    out = []
    for word in re.findall(r"[a-z0-9]+", name):
        word = IRREGULAR.get(word, word)
        if word.endswith("ies") and len(word) > 4:
            word = word[:-3] + "y"
        elif word.endswith("s") and len(word) > 3 and not word.endswith(("ss", "us", "is")):
            word = word[:-1]
        if word not in STOP:
            out.append(word)
    return tuple(out)


def name_index(pages: dict[str, dict]) -> list[tuple[tuple[str, ...], str, str]]:
    """(words, URL, the name matched) for every health topic's title, "also called" and see-also name."""
    index = []
    for url, page in pages.items():
        if page["kind"] != "health topic":
            continue
        for name in [page["title"], *page["also_called"], *page["see_also"]]:
            if w := words(name):
                index.append((w, url, name))
    return index


def match_name(name: str, index: list) -> list[dict]:
    """Topics for a condition name: the same words as a topic name, else the topic names whose words
    all appear in the condition's name, longest first (at most 2 topics). A one-word topic name
    from BROAD doesn't count on its own."""
    target = words(name)
    if not target:
        return []
    exact = sorted({(url, matched) for w, url, matched in index if w == target})
    if exact:
        return [{"url": url, "matched": matched, "how": "same words"} for url, matched in exact[:2]]
    best: dict[str, tuple[int, str]] = {}
    for w, url, matched in index:
        broad = len(w) == 1 and w[0] in BROAD
        if set(w) <= set(target) and not broad and len(w) > best.get(url, (0, ""))[0]:
            best[url] = (len(w), matched)
    if not best:
        return []
    top = max(n for n, _ in best.values())
    picked = sorted((url, matched) for url, (n, matched) in best.items() if n == top)
    return [{"url": url, "matched": matched, "how": "words contained"} for url, matched in picked[:2]]


# --- Build -----------------------------------------------------------------------------------------

def newest(pattern: str) -> Path:
    found = sorted(SNAPSHOT.glob(pattern))
    if not found:
        raise SystemExit(f"Nothing matches data/medlineplus/{pattern}: run `dvc pull` or the download first")
    return found[-1]


def read_overrides(path: Path) -> dict[tuple[str, str], dict]:
    """(system, code) -> {"pages": URLs (none = no page), "why": ...}: Eric-reviewed fixes. The
    pages column holds the code's pages separated by spaces, the most specific first."""
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as fh:
        rows = [r for r in csv.DictReader(fh) if r["code"].strip()]
    return {(r["system"].strip(), r["code"].strip()): {"pages": [canonical(u) for u in r["pages"].split()],
                                                        "why": r["why"].strip()} for r in rows}


def build(topics_file: Path, connect_folder: Path) -> tuple[dict, list[dict]]:
    pages, generated = read_topics(topics_file)
    codes, answers = read_connect(connect_folder)
    overrides = read_overrides(OVERRIDES)
    index = name_index(pages)
    links: dict[str, dict] = {}
    rows = []  # one per code and kind, for the report
    for item in codes:
        found = answers.get((item["system"], item["code"]))
        kept = []
        for page in found or []:
            url, kind = page["url"], page_kind(page["url"])
            if url not in pages:
                text = plain_text(page["html"])
                if kind == "lab test":
                    text = without_references(text)
                if not text:  # other sites' pages often have no summary: a bare link adds nothing
                    continue
                pages[url] = {"title": page["title"], "kind": kind, "site": site_name(url), "text": text,
                              "source": connect_folder.name}
            if url not in kept:
                kept.append(url)
        via = "connect" if kept else ""
        matches = []
        if not kept and any(k in CONDITION_KINDS for k in item["kinds"]):
            matches = match_name(item["name"], index)
            kept = [m["url"] for m in matches]
            via = "name" if kept else ""
        before = list(kept)
        override = overrides.get((item["system"], item["code"]))
        if override is not None:
            kept = list(override["pages"])  # checked below, once every Connect page is in
            via = "override" if kept else ""
        if kept:
            links[f"{item['system']}|{item['code']}"] = {"name": item["name"], "via": via, "pages": kept}
        for kind in item["kinds"]:
            rows.append({"kind": kind, "item": item, "asked": found is not None, "via": via,
                         "pages": kept, "matches": matches, "override": override, "before": before})
    missing = sorted({u for o in overrides.values() for u in o["pages"]} - set(pages))
    if missing:
        raise SystemExit(f"{OVERRIDES.name}: not pages in the snapshot: {', '.join(missing)}")
    meta = {
        "built_by": "medlineplus/build_snapshot.py",
        "topics_file": topics_file.name,
        "topics_generated": generated,
        "connect_run": connect_folder.name,
        "connect_codes": len(codes),
        "pages": len(pages),
        "codes_linked": len(links),
        "attribution": "Information from MedlinePlus.gov, U.S. National Library of Medicine",
    }
    return {"meta": meta, "pages": dict(sorted(pages.items())), "codes": dict(sorted(links.items()))}, rows


# --- Report ----------------------------------------------------------------------------------------

def pct(part: float, whole: float) -> str:
    return f"{100 * part / whole:.0f}%" if whole else "-"


def table(header: list[str], rows: list[list]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return lines + ["| " + " | ".join(str(c).replace("|", "/") for c in row) + " |" for row in rows] + [""]


def report(snapshot: dict, rows: list[dict], output: Path) -> str:
    pages = snapshot["pages"]
    by_kind: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_kind[r["kind"]].append(r)

    def covered(rs: list[dict], pred) -> tuple[int, int]:
        hit = [r for r in rs if pred(r)]
        return len(hit), sum(r["item"]["patients"] for r in hit)

    shown = output.relative_to(REPO).as_posix() if output.is_relative_to(REPO) else output
    lines = [f"# MedlinePlus snapshot build: {snapshot['meta']['topics_file']} + {snapshot['meta']['connect_run']}",
             "", (f"Output: {shown} ({output.stat().st_size / 1e6:.1f} MB): "
                  f"{len(pages)} pages, {len(snapshot['codes'])} codes linked."), ""]
    kinds_of_page = defaultdict(int)
    for page in pages.values():
        kinds_of_page[page["kind"]] += 1
    lines += table(["Page kind", "Pages"], sorted(kinds_of_page.items(), key=lambda kv: -kv[1]))

    summary = []
    for kind, rs in sorted(by_kind.items(), key=lambda kv: -len(kv[1])):
        total = sum(r["item"]["patients"] for r in rs)
        connect = covered(rs, lambda r: r["via"] == "connect")
        either = covered(rs, lambda r: bool(r["pages"]))
        text = covered(rs, lambda r: any(pages[u]["kind"] != "drug" for u in r["pages"]))
        summary.append([kind, len(rs), pct(connect[0], len(rs)), pct(either[0], len(rs)),
                        pct(connect[1], total), pct(either[1], total), pct(text[1], total)])
    lines += ["## Coverage per code type", "",
              ("Codes with at least one page. All = Connect, name matches and overrides. Weighted = "
               "share of the code's patients. \"Not only a drug page\" = weighted share with a page "
               "other than a drug page."), ""]
    lines += table(["Code type", "Codes", "Connect", "All", "Connect, weighted", "All, weighted",
                    "Not only a drug page, weighted"], summary)

    named = sorted((r for r in rows if r["matches"]), key=lambda r: -r["item"]["patients"])
    lines += [f"## Name matches: {len(named)} codes (check that each page fits)", "",
              "Final = the pages the tool uses: the name match, unless an override replaced it.", ""]
    lines += table(["Code", "Name", "Patients", "Name match", "Matched name", "How", "Final"],
                   [[r["item"]["code"], r["item"]["name"], r["item"]["patients"],
                     "; ".join(pages[m["url"]]["title"] for m in r["matches"]),
                     "; ".join(m["matched"] for m in r["matches"]), r["matches"][0]["how"],
                     ("override: " + ("; ".join(pages[u]["title"] for u in r["pages"]) or "no page"))
                     if r["override"] else "same"] for r in named])

    fixed = {(r["item"]["system"], r["item"]["code"]): r for r in rows if r["override"] is not None}
    lines += [f"## Overrides ({OVERRIDES.name}): {len(fixed)} codes", ""]
    lines += table(["Code", "Name", "Patients", "Before", "After", "Why"],
                   [[r["item"]["code"], r["item"]["name"], r["item"]["patients"],
                     "; ".join(pages[u]["title"] for u in r["before"]) or "-",
                     "; ".join(pages[u]["title"] for u in r["pages"]) or "no page", r["override"]["why"]]
                    for r in sorted(fixed.values(), key=lambda r: -r["item"]["patients"])])

    misses = sorted((r for r in rows if r["kind"] in CONDITION_KINDS and not r["pages"]),
                    key=lambda r: -r["item"]["patients"])
    lines += [f"## Health conditions still without a page: {len(misses)}", ""]
    lines += table(["Code", "Name", "Patients"],
                   [[r["item"]["code"], r["item"]["name"], r["item"]["patients"]] for r in misses])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--topics", type=Path, help="health topic XML (default: newest data/medlineplus/mplus_topics_*.xml)")
    parser.add_argument("--connect", type=Path, help="Connect run folder (default: newest data/medlineplus/connect-*)")
    parser.add_argument("--out", type=Path, default=OUTPUT, help=f"default {OUTPUT.relative_to(REPO).as_posix()}")
    parser.add_argument("--report", type=Path, default=REPORT, help=f"default {REPORT.relative_to(REPO).as_posix()}")
    args = parser.parse_args()
    topics_file = args.topics or newest("mplus_topics_*.xml")
    connect_folder = args.connect or newest("connect-*/")

    snapshot, rows = build(topics_file, connect_folder)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(snapshot, indent=1, ensure_ascii=False) + "\n", encoding="utf-8",
                        newline="\n")  # the same bytes on Windows
    args.report.parent.mkdir(parents=True, exist_ok=True)
    text = report(snapshot, rows, args.out.resolve())
    args.report.write_text(text + "\n", encoding="utf-8", newline="\n")
    print(text.split("## Name matches")[0])
    print(f"Wrote {args.out}\nReport: {args.report}")


if __name__ == "__main__":
    main()
