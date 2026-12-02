# Ask Claude to write patient questions and cited answers for each seed (see build_seeds.py).
# Writes one JSON line per seed; rerunning skips seeds already in --out, so a stopped run resumes.
#
#   uv run --env-file ../secrets/secrets.env --with anthropic python evaluation/datasets/synth/generate.py \
#       --seeds data/processed/synth-qa/<run>/seeds.jsonl --out data/processed/synth-qa/<run>/gen-sonnet.jsonl
#   ... --dry-run     print the first prompt and a cost estimate, no API calls
#   ... --provider bedrock     Amazon Bedrock with AWS credentials (--with "anthropic[bedrock]");
#                              claude-sonnet-5-5 becomes the inference profile us.anthropic.claude-sonnet-5-5
import argparse
import hashlib
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

PROMPT = Path(__file__).with_name("prompt.md")
sys.path.insert(0, str(Path(__file__).parent))
from build_seeds import reason_of


def reason(seed: dict) -> str:  # seeds built before reasons existed get the same reason by hash
    return seed.get("reason") or reason_of(seed["seed_id"])
QUESTION_TYPES = ["latest_value", "trend", "current_medicines", "condition_status", "condition_history",
                  "event", "care_plan", "visit", "explanation",
                  "all_medicines", "all_conditions", "visit_count", "last_visit", "measurement_trend"]
SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"question": {"type": "string"},
                       "question_type": {"type": "string", "enum": QUESTION_TYPES},
                       "answer": {"type": "string"}},
        "required": ["question", "question_type", "answer"],
        "additionalProperties": False}}},
    "required": ["items"],
    "additionalProperties": False,
}
# USD per million tokens (input, output), Claude API standard rates, Nov 2026; Batch API is half
PRICES = {"claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50), "claude-opus-5-5": (4.0, 20.0)}


# The user message for one seed: who is asking, the condition, and its records with their tags
def render(seed: dict) -> str:
    p, c = seed["patient"], seed["condition"]
    if seed.get("kind") == "record":
        about = [f"Topic: {c['name']}. These records are the complete set for this topic in the patient's record."]
    else:
        about = [f"Condition: {c['name']}",
                 f"Status: {c['status']}; first recorded {c['first_onset']}; episodes: {c['episodes']}"]
        if c.get("course") == "acute" and any(r["cite"] and r["cite"][0].startswith("Observation/") for r in seed["records"]):
            # These readings come only from the condition's own visits; newer ones may exist elsewhere
            about.append("Readings shown are from this condition's own visits only: a question about a reading asks "
                         "about that visit (\"my temperature when I had strep\"), not the latest overall.")
    lines = [f"Patient: {p['gender']}, age {p['age']}, voice: {p['voice']}", *about,
             f"Write {seed['questions']} question{'s' if seed['questions'] > 1 else ''}."
             + (f" Question type: {seed['question_type']}." if seed.get("question_type") else "")
             + (f" Question style: {seed['style']}" + (f" (reason: {reason(seed)})" if seed.get("style") == "context" else "")
                + "." if seed.get("style") else ""),
             "", "Records:"]
    for item in seed["records"]:
        if item["chunk_id"].startswith("series:"):
            lines.append(item["text"])  # a history carries one tag per reading
        else:
            lines.append(" ".join(f"[{c}]" for c in item["cite"]) + " " + item["text"])
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def make_client(provider: str):
    import anthropic
    if provider == "bedrock":
        return anthropic.AnthropicBedrock(max_retries=6)  # AWS credentials and region from the environment
    return anthropic.Anthropic(max_retries=6)  # ANTHROPIC_API_KEY from the environment


def generate(client, args, system: str, seed: dict) -> dict:
    output_config = {"effort": args.effort}
    if not args.no_schema:
        output_config["format"] = {"type": "json_schema", "schema": SCHEMA}
    response = client.messages.create(
        model=args.model, max_tokens=args.max_tokens, output_config=output_config,
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": render(seed)}],
    )
    text = next((b.text for b in response.content if b.type == "text"), "")
    u = response.usage
    row = {"seed_id": seed["seed_id"], "attempt": seed.get("_attempt", 1), "model": args.model, "provider": args.provider,
           "prompt_sha": hashlib.sha256(system.encode()).hexdigest()[:12], "stop_reason": response.stop_reason,
           "usage": {"input": u.input_tokens, "output": u.output_tokens,
                     "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0,
                     "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0}}
    try:
        row["items"] = json.loads(text[text.find("{"):text.rfind("}") + 1])["items"]
    except (ValueError, KeyError) as e:
        row["error"], row["raw"] = f"bad JSON: {e}", text
    return row


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=Path("generations.jsonl"))
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--provider", choices=["anthropic", "bedrock"], default="anthropic")
    ap.add_argument("--effort", choices=["low", "medium", "high"], default="low")
    ap.add_argument("--max-tokens", type=int, default=8000)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, help="generate at most this many seeds")
    ap.add_argument("--only", nargs="*", help="seed IDs to generate")
    ap.add_argument("--no-schema", action="store_true", help="don't send the JSON schema (if a platform rejects it)")
    ap.add_argument("--redo", type=Path, help="generate these seeds again (IDs, one per line): assemble.py's .redo.txt")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if args.provider == "bedrock" and "." not in args.model:
        args.model = f"us.anthropic.{args.model}"  # Bedrock's US cross-region inference profile
    args.out.parent.mkdir(parents=True, exist_ok=True)

    system = PROMPT.read_text(encoding="utf-8")
    seeds = [json.loads(line) for line in args.seeds.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.only:
        seeds = [s for s in seeds if s["seed_id"] in set(args.only)]
    done, attempts = set(), {}
    if args.out.exists():
        for line in args.out.read_text(encoding="utf-8").splitlines():
            if line.strip():
                g = json.loads(line)
                attempts[g["seed_id"]] = attempts.get(g["seed_id"], 0) + 1
                if "error" not in g:
                    done.add(g["seed_id"])
    if args.redo:  # a second attempt for seeds whose answers were rejected or flagged
        redo = set(args.redo.read_text(encoding="utf-8").split())
        todo = [s for s in seeds if s["seed_id"] in redo][:args.limit]
    else:
        todo = [s for s in seeds if s["seed_id"] not in done][:args.limit]
    for s in todo:
        s["_attempt"] = attempts.get(s["seed_id"], 0) + 1

    if args.dry_run:
        print(system, "\n----- user message for", todo[0]["seed_id"], "-----\n" + render(todo[0]))
        tokens_in = sum(len(system) + len(render(s)) for s in todo) / 3  # IDs make text token-dense
        tokens_out = 450 * sum(s["questions"] for s in todo)  # ~450 tokens per pair at low effort
        price_in, price_out = PRICES.get(args.model.split(".")[-1], (0, 0))
        print(f"{len(todo)} seeds to generate (~{tokens_in/1e6:.2f}M input, ~{tokens_out/1e6:.2f}M output tokens); "
              f"~${(tokens_in * price_in + tokens_out * price_out) / 1e6:.2f} at {args.model} standard rates, "
              f"before prompt caching")
        return

    client, lock, totals, failed = make_client(args.provider), threading.Lock(), {}, 0
    with args.out.open("a", encoding="utf-8") as out, ThreadPoolExecutor(args.workers) as pool:
        futures = {pool.submit(generate, client, args, system, s): s for s in todo}
        for n, future in enumerate(as_completed(futures), start=1):
            try:
                row = future.result()
            except Exception as e:  # noqa: BLE001 (after the SDK's own retries)
                row = {"seed_id": futures[future]["seed_id"], "error": f"{type(e).__name__}: {e}"}
            with lock:
                out.write(json.dumps(row) + "\n"); out.flush()
                failed += "error" in row
                for k, v in row.get("usage", {}).items():
                    totals[k] = totals.get(k, 0) + v
            print(f"[{n}/{len(todo)}] {row['seed_id']} {'ERROR ' + row['error'][:80] if 'error' in row else 'ok'}",
                  file=sys.stderr)
    price_in, price_out = PRICES.get(args.model.split(".")[-1], (0, 0))
    cost = (totals.get("input", 0) * price_in + totals.get("cache_write", 0) * price_in * 1.25
            + totals.get("cache_read", 0) * price_in * 0.1 + totals.get("output", 0) * price_out) / 1e6
    print(f"done: {len(todo) - failed} ok, {failed} failed; tokens {totals}; ~${cost:.2f}")


if __name__ == "__main__":
    main()
