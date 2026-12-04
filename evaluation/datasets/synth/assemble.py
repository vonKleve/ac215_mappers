# Check generated Q&A against the seeds and write it in EV-1's row format, plus the answer.
# Rejects an answer that cites nothing, cites a tag not in its seed or a malformed one, or (whole-record topics)
# leaves out part of the complete answer set. Flags (keeps, unless --strict) dates and numbers that
# don't appear in the records the answer cites, and questions that copy 3+ words from a record.
# Seeds with a rejected or flagged answer go to <out>.redo.txt for one more attempt
# (generate.py --redo); the report compares the question types with their targets.
#
#   python evaluation/datasets/synth/assemble.py --seeds data/processed/synth-qa/<run>/seeds.jsonl \
#       --generations data/processed/synth-qa/<run>/gen-sonnet.jsonl --out data/processed/synth-qa/<run>/qa-sonnet.jsonl
#
# The chunk file (for gold_chunks) is the seeds' dataset's, unless --chunks names another.
import argparse
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from build_seeds import TYPE_SHARE, chunks_of, reason_of

TAG = re.compile(r"\[([A-Za-z]+)/([0-9a-f-]{36})\]")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
SPLIT = {"train": "dev", "val": "test"}  # seeds built before the names matched map_evaluation's
ANY_TAG = re.compile(r"\[([A-Z][A-Za-z]+)/([^\]\n]*)\]")  # anything shaped like a tag, valid or not
MONTHS = "January February March April May June July August September October November December".split()  # noqa: SIM905
LONG_DATE = re.compile(r"\b(" + "|".join(MONTHS) + r")\s+(\d{1,2}),\s*(\d{4})\b")
MONTH_YEAR = re.compile(r"\b(" + "|".join(MONTHS) + r")\s+(\d{4})\b")
ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?![\w])")
UNIT = re.compile(r"\d\s*(?:Cel\b|\{[^}]*\}|[^\s\[\]]*\[[A-Za-z_]+\])")  # coded units: Cel, {score}, mm[Hg], /[HPF]
META = re.compile(r"\b(records? (shown|provided|given)|provided (records?|data)|seed|chunk)\b", re.IGNORECASE)
WORD = re.compile(r"[a-z0-9]+")
STOP = set("the a an and or of to in on for my me i is was were be been am are what when how did do does have has had "  # noqa: SIM905
           "it its this that with at by from about any still last most recent ever which who why can get got there "
           "their they them our your you after before since over long many much".split())
COMPLETE = {"all_medicines": "MedicationRequest", "all_conditions": "Condition", "visit_count": "Encounter",
            "last_visit": "Encounter"}  # whole-record topics: every record of this type in the seed must be cited
VOICE_PARENT = re.compile(r"\b(?:(?:my|our) (?:son|daughter|kid|child|baby|boy|girl|toddler)|(?:son|daughter|kid|child|toddler)'?s)\b", re.IGNORECASE)
VOICE_CHILD = re.compile(r"\b(?:(?:my|our) (?:son|daughter|kid|child|boy|girl|toddler)|(?:son|daughter|kid|child|toddler)'?s)\b", re.IGNORECASE)
COUNT = re.compile(r"\s+(?:active\s+|current\s+|different\s+)?(?:medicines|medications|meds|prescriptions|conditions|"
                   r"visits|times|readings|episodes|records|pregnancies)\b", re.IGNORECASE)  # "12 active medicines": a count


def check(item: dict, seed: dict) -> tuple[list[str], list[str], list[str]]:
    """Returns (cited tags, errors that reject the item, flags)."""
    answer, question = item["answer"], item["question"]
    allowed = {c for r in seed["records"] for c in r["cite"]}
    tags = list(dict.fromkeys(f"{t}/{i}" for t, i in TAG.findall(answer)))
    errors, flags = [], []
    if not tags:
        errors.append("no citations")
    errors += [f"tag not in seed: {t}" for t in tags if t not in allowed]
    # A miscopied ID that is no longer a full UUID would otherwise read as plain text
    errors += [f"malformed tag: [{t}/{i}]" for t, i in ANY_TAG.findall(answer) if not TAG.fullmatch(f"[{t}/{i}]")]
    if UUID.search(question) or TAG.search(question):
        errors.append("question contains an ID")
    if not question.strip() or not answer.strip():
        errors.append("empty question or answer")
    # A whole-record topic's records are its complete answer set: the answer must cite all of them
    if seed.get("kind") == "record":
        if seed["question_type"] in COMPLETE:
            need = [c for r in seed["records"] for c in r["cite"] if c.startswith(COMPLETE[seed["question_type"]] + "/")]
        else:  # a measurement trend must at least cite the newest reading shown
            need = [TAG.findall(seed["records"][0]["text"])[-1]] if TAG.findall(seed["records"][0]["text"]) else []
            need = [f"{t}/{i}" for t, i in need]
        missing = [c for c in need if c not in tags]
        if missing:
            errors.append(f"incomplete: cites {len(need) - len(missing)} of the {len(need)} records the topic needs")
    # The text of the records the answer cites: dates and values must come from there
    cited_text = "\n".join(r["text"] for r in seed["records"] if set(r["cite"]) & set(tags))
    body = TAG.sub(" ", answer)
    for m in LONG_DATE.finditer(body):
        iso = f"{m[3]}-{MONTHS.index(m[1]) + 1:02d}-{int(m[2]):02d}"
        if iso not in cited_text:
            errors.append(f"date not in cited records: {m[0]}")
    for m in ISO_DATE.finditer(body):
        if m[0] not in cited_text:
            errors.append(f"date not in cited records: {m[0]}")
    rest = ISO_DATE.sub(" ", LONG_DATE.sub(" ", body))
    for m in MONTH_YEAR.finditer(rest):
        if f"{m[2]}-{MONTHS.index(m[1]) + 1:02d}" not in cited_text:
            flags.append(f"month not in cited records: {m[0]}")
    rest = MONTH_YEAR.sub(" ", rest)
    for m in NUMBER.finditer(rest):
        value = m[0]
        if "." not in value and (int(value) < 10 or COUNT.match(rest, m.end())):
            continue  # counts ("12 active medicines") and small general numbers ("every 3 months")
        if not re.search(r"(?<![\d.])" + re.escape(value) + r"(?![\d])", cited_text):
            flags.append(f"number not in cited records: {value}")
    # A run of 3+ words copied from a cited record into the question. Patients do use their own
    # diagnosis's name, so a run made only of the seed condition's words (and stop words) is allowed
    qwords = WORD.findall(question.lower())
    rwords = " " + " ".join(WORD.findall(cited_text.lower())) + " "
    name = set()
    if seed.get("kind", "condition") == "condition":
        name = set(WORD.findall(re.sub(r"\([^)]*\)$", "", seed["condition"]["name"].strip()).lower()))
    for i in range(len(qwords) - 2):
        phrase = " ".join(qwords[i:i + 3])
        if name and all(w in name or w in STOP for w in qwords[i:i + 3]):
            continue
        if f" {phrase} " in rwords:
            flags.append(f"copied phrase: '{phrase}'")
            break
    if META.search(answer):
        flags.append("talks about the data instead of 'your record'")
    flags += [f"coded unit: '{m[0]}'" for m in UNIT.finditer(body)]
    if seed.get("question_type") and item["question_type"] != seed["question_type"]:
        flags.append(f"type {item['question_type']} instead of the requested {seed['question_type']}")
    if seed["patient"]["voice"] == "parent" and not VOICE_PARENT.search(question) or \
            seed["patient"]["voice"] == "self" and VOICE_CHILD.search(question):
        flags.append("voice does not match the patient's age")
    return tags, errors, flags


# Share of the question's content words that appear in the records it cites (reported, not enforced)
def overlap(question: str, seed: dict, tags: list[str]) -> float | None:
    words = [w for w in WORD.findall(question.lower()) if len(w) > 2 and w not in STOP]
    text = " ".join(r["text"] for r in seed["records"] if set(r["cite"]) & set(tags)).lower()
    return sum(bool(re.search(r"\b" + re.escape(w), text)) for w in words) / len(words) if words else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=Path, required=True)
    ap.add_argument("--generations", type=Path, nargs="+", required=True)
    ap.add_argument("--chunks", type=Path, help="default: data/processed/<the seeds' dataset>/chunks.jsonl")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--strict", action="store_true", help="reject flagged answers too")
    ap.add_argument("--exclude", type=Path, help="qids a review found wrong, one per line, '#' and a reason after it")
    args = ap.parse_args()

    seeds = {s["seed_id"]: s for s in map(json.loads, args.seeds.read_text(encoding="utf-8").splitlines()) if s}
    if not args.chunks:
        datasets = {s["dataset"] for s in seeds.values()}
        if len(datasets) != 1:
            ap.error(f"seeds come from {len(datasets)} datasets; name the chunk file with --chunks")
        args.chunks = chunks_of(datasets.pop())
    generations, attempts = {}, Counter()
    for path in args.generations:  # a later attempt wins for the same seed
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                g = json.loads(line)
                attempts[g["seed_id"], g.get("prompt_sha")] += 1
                if "items" in g:
                    generations[g["seed_id"]] = g
    patients = {seeds[s]["patient_id"] for s in generations if s in seeds}
    holding = defaultdict(lambda: defaultdict(set))  # patient -> FHIR ID -> chunk IDs holding it
    with args.chunks.open(encoding="utf-8") as f:
        for line in f:
            c = json.loads(line)
            if c["patient_id"] in patients:
                for s in c["source_ids"]:
                    holding[c["patient_id"]][s.rsplit("/", 1)[-1]].add(c["id"])

    excluded = {}
    if args.exclude:
        for line in args.exclude.read_text(encoding="utf-8").splitlines():
            qid, _, reason = line.partition("#")
            if qid.strip():
                excluded[qid.strip()] = reason.strip() or "excluded by review"  # "qid" or "qid@attempt"
    rows, rejected, stats, redo, overlaps = [], [], Counter(), set(), []
    by_type = defaultdict(Counter)
    for seed_id, g in sorted(generations.items()):
        seed = seeds.get(seed_id)
        if seed is None:
            stats["generation for unknown seed"] += 1
            continue
        for k, item in enumerate(g["items"], start=1):
            tags, errors, flags = check(item, seed)
            qid = f"syn-{seed_id}-{k}"
            hit = excluded.get(qid) or excluded.get(f"{qid}@{g.get('attempt', 1)}")
            if hit:
                errors = errors + [f"excluded by review: {hit}"]
                stats["excluded by review"] += 1
            qtype = seed.get("question_type") or item["question_type"]
            if (errors or flags) and attempts[seed_id, g.get("prompt_sha")] < 2:
                redo.add(seed_id)  # one more attempt
            if errors or (args.strict and flags):
                rejected.append({"qid": qid, "errors": errors, "flags": flags, **item})
                stats["rejected"] += 1
                by_type[qtype]["rejected"] += 1
                continue
            by_type[qtype]["kept"] += 1
            by_type[qtype]["flagged"] += bool(flags)
            ov = overlap(item["question"], seed, tags)
            if ov is not None:
                overlaps.append(ov)
            gold_ids = sorted({t.split("/", 1)[1] for t in tags})
            gold_chunks = defaultdict(list)
            for gid in gold_ids:
                for chunk_id in holding[seed["patient_id"]].get(gid, ()):
                    gold_chunks[chunk_id].append(gid)
            rows.append({
                "qid": qid, "question": item["question"], "question_type": item["question_type"],
                "patient_id": seed["patient_id"], "split": SPLIT.get(seed["split"], seed["split"]), "expected_behavior": "answer",
                "expected_facts": {}, "gold": {"gold_ids": gold_ids,
                                              "gold_chunks": {c: sorted(v) for c, v in sorted(gold_chunks.items())}},
                "response": item["answer"], "kind": seed.get("kind", "condition"),
                "condition": seed["condition"]["name"], "seed_id": seed_id,
                "dataset": seed["dataset"],
                "style": seed.get("style"), "reason": seed.get("reason") or (reason_of(seed_id) if seed.get("style") == "context" else None),
                "generator": {"model": g["model"], "prompt_sha": g.get("prompt_sha"), "attempt": g.get("attempt")},
                "flags": flags,
            })
            stats["kept"] += 1
            stats["kept with flags"] += bool(flags)
    args.out.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    rejected_path = args.out.with_name(args.out.stem + ".rejected.jsonl")
    rejected_path.write_text("".join(json.dumps(r) + "\n" for r in rejected), encoding="utf-8")
    redo_path = args.out.with_name(args.out.stem + ".redo.txt")
    redo_path.write_text("".join(f"{s}\n" for s in sorted(redo)), encoding="utf-8")
    print(dict(stats), "| splits:", dict(Counter(r["split"] for r in rows)))
    n = sum(sum(c.values()) - c["flagged"] for c in by_type.values())
    print(f"{'type':18} {'target':>6} {'actual':>6} {'kept':>5} {'flagged':>7} {'rejected':>8}")
    for t in TYPE_SHARE:
        c = by_type.get(t, Counter())
        print(f"{t:18} {TYPE_SHARE[t]:6.0%} {(c['kept'] + c['rejected']) / n if n else 0:6.0%} {c['kept']:5} "
              f"{c['flagged']:7} {c['rejected']:8}")
    if overlaps:
        print(f"question words found in cited records: median {statistics.median(overlaps):.0%} (limit 50%)")
    words = defaultdict(list)  # question length by wording style: a quick check that styles differ
    for r in rows:
        if r["style"]:
            words[r["style"]].append(len(r["question"].split()))
    if words:
        print("question words by style (median):",
              ", ".join(f"{s} {statistics.median(v):g} (n={len(v)})" for s, v in sorted(words.items())))
    print(f"wrote {args.out}, {rejected_path} and {redo_path} ({len(redo)} seeds to generate again)")


if __name__ == "__main__":
    main()
