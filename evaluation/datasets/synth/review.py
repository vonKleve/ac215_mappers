# Build a review page for generated Q&A: one self-contained HTML file to open in a browser.
# For each pair it shows the question, the answer with clickable citations (the cited record's
# chunk text, raw FHIR and an "Open in HAPI" link), the seed the LLM saw, and the patient's
# conditions and medicines. Verdicts (OK / Problem / Unsure + a note) are kept in the browser and
# exported as JSON with the "Export verdicts" button.
#
#   python evaluation/datasets/synth/review.py --seeds data/processed/synth-qa/<run>/seeds.jsonl \
#       --qa data/processed/synth-qa/<run>/qa-sonnet.jsonl --out data/processed/synth-qa/<run>/review-sonnet.html
#
# The raw FHIR is the seeds' dataset's, unless --fhir-dir names another folder.
import argparse
import base64
import json
import random
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from build_seeds import fhir_dir_of  # noqa: E402

TAG = re.compile(r"\[([A-Za-z]+)/([0-9a-f-]{36})\]")
END_DATE = date(2026, 10, 1)  # Synthea end date, for ages


def coding(resource: dict, field: str = "code") -> dict:
    return ((resource.get(field) or {}).get("coding") or [{}])[0]


# A resource as it is worth reading: narrative dropped, base64 notes decoded
def readable(resource: dict) -> dict:
    r = {k: v for k, v in resource.items() if k != "text"}
    for key in ("presentedForm", "content"):
        parts = r.get(key)
        if isinstance(parts, list):
            r[key] = []
            for part in parts:
                part = dict(part.get("attachment", part))
                if "data" in part:
                    try:
                        part["data (decoded)"] = base64.b64decode(part.pop("data")).decode("utf-8", "replace")[:6000]
                    except ValueError:
                        part["data"] = "(could not decode)"
                r[key].append(part)
    return r


def patient_summary(resources: list[dict]) -> dict:
    p = next(r for r in resources if r["resourceType"] == "Patient")
    born = date.fromisoformat(p["birthDate"])
    name = (p.get("name") or [{}])[0]
    full = " ".join(name.get("given", []) + [name.get("family", "")])
    meds = {r["id"]: r for r in resources if r["resourceType"] == "Medication"}

    def drug(m):
        if "medicationCodeableConcept" in m:
            return coding(m, "medicationCodeableConcept").get("display")
        ref = m["medicationReference"]["reference"].rsplit(":", 1)[-1].rsplit("/", 1)[-1]
        return coding(meds.get(ref, {})).get("display", "(medication by reference)")
    conditions = sorted(({"id": r["id"], "name": coding(r).get("display"), "status": coding(r, "clinicalStatus").get("code"),
                          "onset": r.get("onsetDateTime", "")[:10], "end": r.get("abatementDateTime", "")[:10]}
                         for r in resources if r["resourceType"] == "Condition"), key=lambda c: c["onset"], reverse=True)
    medicines = sorted(({"id": r["id"], "name": drug(r), "status": r.get("status"), "date": r.get("authoredOn", "")[:10]}
                        for r in resources if r["resourceType"] == "MedicationRequest"), key=lambda m: m["date"], reverse=True)
    return {"name": re.sub(r"\d", "", full).strip(), "gender": p.get("gender"), "born": p["birthDate"],
            "age": END_DATE.year - born.year - ((END_DATE.month, END_DATE.day) < (born.month, born.day)),
            "conditions": conditions, "medicines": medicines}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=Path, required=True)
    ap.add_argument("--qa", type=Path, required=True)
    ap.add_argument("--fhir-dir", type=Path, help="default: data/raw/<the seeds' dataset>/fhir")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--hapi", default="http://localhost:8080/fhir", help="HAPI base URL for the Open in HAPI links")
    ap.add_argument("--sample", type=int, help="review a random sample of this many pairs (same sample every time)")
    args = ap.parse_args()

    seeds = {s["seed_id"]: s for s in map(json.loads, args.seeds.read_text(encoding="utf-8").splitlines()) if s}
    if not args.fhir_dir:
        datasets = {s["dataset"] for s in seeds.values()}
        if len(datasets) != 1:
            ap.error(f"seeds come from {len(datasets)} datasets; name the FHIR folder with --fhir-dir")
        args.fhir_dir = fhir_dir_of(datasets.pop())
    qa = [json.loads(l) for l in args.qa.read_text(encoding="utf-8").splitlines() if l.strip()]
    if args.sample and args.sample < len(qa):
        qa = sorted(random.Random(0).sample(qa, args.sample), key=lambda r: r["qid"])
    patients, resources = {}, {}
    for pid in sorted({r["patient_id"] for r in qa}):
        bundle = json.loads((args.fhir_dir / f"{pid}.json").read_text(encoding="utf-8"))
        res = [e["resource"] for e in bundle["entry"]]
        patients[pid] = patient_summary(res)
        by_id = {r["id"]: r for r in res}
        # Raw FHIR for every record a seed shows outside a history, and every record an answer cites
        wanted = {c.split("/", 1)[1] for r in qa if r["patient_id"] == pid for c in
                  [f"{t}/{i}" for t, i in TAG.findall(r["response"])]}
        wanted |= {c.split("/", 1)[1] for r in qa if r["patient_id"] == pid
                   for rec in seeds[r["seed_id"]]["records"] if not rec["chunk_id"].startswith("series:") for c in rec["cite"]}
        resources.update({i: readable(by_id[i]) for i in wanted if i in by_id})
    used = {r["seed_id"] for r in qa}
    data = {"title": args.qa.name, "hapi": args.hapi.rstrip("/"), "qa": qa, "patients": patients,
            "seeds": {k: {"condition": v["condition"], "records": v["records"], "question_type": v.get("question_type")}
                      for k, v in seeds.items() if k in used},
            "resources": resources}
    blob = json.dumps(data).replace("</", "<\\/")
    args.out.write_text(PAGE.replace("__DATA__", blob), encoding="utf-8")
    print(f"wrote {args.out}: {len(qa)} pairs, {len(patients)} patients, {len(resources)} FHIR records, "
          f"{args.out.stat().st_size / 1e6:.1f} MB")


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>MAP synthetic Q&A review</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root { --ink:#1d2433; --quiet:#5b6577; --line:#d9dee7; --bg:#f6f7f9; --card:#fff; --accent:#2f5bd3;
  --ok:#1f7a4d; --bad:#b3261e; --unsure:#9a6700; }
* { box-sizing:border-box; }
body { margin:0; font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif; color:var(--ink); background:var(--bg); }
header { position:sticky; top:0; z-index:5; background:var(--card); border-bottom:1px solid var(--line); padding:12px 20px; }
header h1 { font-size:17px; margin:0 0 8px; }
.bar { display:flex; flex-wrap:wrap; gap:10px; align-items:center; font-size:13px; color:var(--quiet); }
.bar select, .bar button, .bar label { font:inherit; }
.bar button { border:1px solid var(--line); background:var(--card); border-radius:6px; padding:4px 10px; cursor:pointer; }
.progress { margin-left:auto; }
.layout { display:grid; grid-template-columns:minmax(0,1fr) 440px; gap:16px; padding:16px 20px; align-items:start; }
@media (max-width:1100px) { .layout { grid-template-columns:1fr; } #panel { position:static; max-height:none; } }
.card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:14px 16px; margin-bottom:14px; }
.card.v-ok { border-left:4px solid var(--ok); } .card.v-problem { border-left:4px solid var(--bad); } .card.v-unsure { border-left:4px solid var(--unsure); }
.meta { font-size:12.5px; color:var(--quiet); display:flex; flex-wrap:wrap; gap:6px 12px; }
.pill { background:#eef1f6; border-radius:999px; padding:1px 8px; }
.q { font-size:17px; font-weight:600; margin:8px 0 6px; }
.a { white-space:pre-wrap; }
.cite { display:inline-block; font-size:12px; border:1px solid var(--line); border-radius:6px; padding:0 6px; margin:0 2px;
  cursor:pointer; background:#f3f6fd; color:var(--accent); vertical-align:1px; }
.cite.on { background:var(--accent); color:#fff; border-color:var(--accent); }
.flags { color:var(--bad); font-size:13px; margin-top:6px; }
.tools { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-top:10px; font-size:13px; }
.tools button { border:1px solid var(--line); background:var(--card); border-radius:6px; padding:3px 10px; cursor:pointer; font:inherit; }
.tools button.sel-ok { background:var(--ok); color:#fff; border-color:var(--ok); }
.tools button.sel-problem { background:var(--bad); color:#fff; border-color:var(--bad); }
.tools button.sel-unsure { background:var(--unsure); color:#fff; border-color:var(--unsure); }
.tools textarea { flex:1 1 260px; min-height:30px; font:inherit; border:1px solid var(--line); border-radius:6px; padding:4px 8px; }
details { margin-top:8px; } summary { cursor:pointer; color:var(--quiet); font-size:13px; }
.rec { font:12.5px/1.45 ui-monospace,SFMono-Regular,Consolas,monospace; white-space:pre-wrap; border-top:1px dashed var(--line); padding:6px 0; }
.rec.cited { background:#fff7d6; }
table { border-collapse:collapse; width:100%; font-size:12.5px; } td, th { text-align:left; padding:3px 6px; border-bottom:1px solid var(--line); vertical-align:top; }
th { color:var(--quiet); font-weight:600; }
#panel { position:sticky; top:96px; max-height:calc(100vh - 112px); overflow:auto; }
#panel pre { font:12px/1.45 ui-monospace,SFMono-Regular,Consolas,monospace; white-space:pre-wrap; word-break:break-word; background:#f6f7f9; border-radius:6px; padding:8px; }
#panel h2 { font-size:15px; margin:0 0 6px; }
.hint { color:var(--quiet); font-size:13px; }
a { color:var(--accent); }
</style></head><body>
<header><h1>MAP synthetic Q&amp;A review · <span id="title"></span></h1>
<div class="bar">
 <label>Patient <select id="f-patient"><option value="">all</option></select></label>
 <label>Type <select id="f-type"><option value="">all</option></select></label>
 <label>Verdict <select id="f-verdict"><option value="">all</option><option value="none">not reviewed</option><option value="ok">OK</option><option value="problem">Problem</option><option value="unsure">Unsure</option></select></label>
 <label><input type="checkbox" id="f-flagged"> flagged only</label>
 <button id="export">Export verdicts</button>
 <span class="progress" id="progress"></span>
</div></header>
<div class="layout"><main id="list"></main>
<aside id="panel" class="card"><h2>Record</h2><p class="hint">Click a citation in an answer to see the record it points to: the text the search index holds, the raw FHIR, and a link to open it in HAPI.</p></aside></div>
<script>
const D = __DATA__;
const KEY = 'map-synth-review:' + D.title + ':';
const store = { get(k) { try { return JSON.parse(localStorage.getItem(KEY + k) || 'null'); } catch (e) { return null; } },
                set(k, v) { try { localStorage.setItem(KEY + k, JSON.stringify(v)); } catch (e) {} } };
const verdicts = {}; D.qa.forEach(r => { verdicts[r.qid] = store.get(r.qid) || {verdict: '', note: ''}; });
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
document.getElementById('title').textContent = D.title + ' (' + D.qa.length + ' pairs)';

const fp = document.getElementById('f-patient'), ft = document.getElementById('f-type');
Object.entries(D.patients).forEach(([id, p]) => fp.insertAdjacentHTML('beforeend', `<option value="${id}">${esc(p.name)} (${p.gender[0]}, ${p.age})</option>`));
[...new Set(D.qa.map(r => r.question_type))].sort().forEach(t => ft.insertAdjacentHTML('beforeend', `<option>${t}</option>`));

function answerHtml(text, qid) {
  return esc(text).replace(/\[([A-Za-z]+)\/([0-9a-f-]{36})\]/g, (m, t, id) =>
    `<span class="cite" data-type="${t}" data-id="${id}" data-qid="${qid}" title="${t}/${id}">${t} …${id.slice(-4)}</span>`);
}
function seedHtml(r) {
  const s = D.seeds[r.seed_id], cited = new Set(r.gold.gold_ids);
  return s.records.map(rec => {
    const hit = rec.cite.some(c => cited.has(c.split('/')[1]));
    return `<div class="rec${hit ? ' cited' : ''}">${esc(rec.text)}</div>`;
  }).join('');
}
function patientHtml(pid) {
  const p = D.patients[pid];
  const cond = p.conditions.map(c => `<tr><td>${esc(c.name)}</td><td>${c.status}</td><td>${c.onset}</td><td>${c.end}</td></tr>`).join('');
  const meds = p.medicines.slice(0, 40).map(m => `<tr><td>${esc(m.name)}</td><td>${m.status}</td><td>${m.date}</td></tr>`).join('');
  return `<p class="hint">${esc(p.name)}, ${p.gender}, born ${p.born} (age ${p.age} at the data's end date). All conditions and the 40 newest prescriptions, from the raw FHIR.</p>
    <table><tr><th>Condition</th><th>Status</th><th>Onset</th><th>Ended</th></tr>${cond}</table><br>
    <table><tr><th>Medicine</th><th>Status</th><th>Prescribed</th></tr>${meds}</table>`;
}
function card(r) {
  const p = D.patients[r.patient_id], s = D.seeds[r.seed_id], v = verdicts[r.qid];
  const flags = r.flags.length ? `<div class="flags">Checks flagged: ${esc(r.flags.join('; '))}</div>` : '';
  return `<div class="card ${v.verdict ? 'v-' + v.verdict : ''}" id="c-${r.qid}">
   <div class="meta"><b>${r.qid}</b><span>${esc(p.name)} · ${p.gender} · ${p.age}</span>
    <span class="pill">${esc(s.condition.name)} · ${s.condition.status}</span><span class="pill">${r.question_type}</span>
    <span>${r.gold.gold_ids.length} gold IDs · ${Object.keys(r.gold.gold_chunks).length} gold chunks · ${r.split}</span></div>
   <div class="q">${esc(r.question)}</div>
   <div class="a">${answerHtml(r.response, r.qid)}</div>${flags}
   <details><summary>Seed: the ${s.records.length} records the LLM saw (cited ones highlighted)</summary>${seedHtml(r)}</details>
   <details><summary>Patient: all conditions and medicines</summary>${patientHtml(r.patient_id)}</details>
   <div class="tools" data-qid="${r.qid}">
    <button data-v="ok" class="${v.verdict === 'ok' ? 'sel-ok' : ''}">OK</button>
    <button data-v="problem" class="${v.verdict === 'problem' ? 'sel-problem' : ''}">Problem</button>
    <button data-v="unsure" class="${v.verdict === 'unsure' ? 'sel-unsure' : ''}">Unsure</button>
    <textarea placeholder="Note: what is wrong or what should change">${esc(v.note)}</textarea></div></div>`;
}
function render() {
  const pf = fp.value, tf = ft.value, vf = document.getElementById('f-verdict').value, ff = document.getElementById('f-flagged').checked;
  const rows = D.qa.filter(r => (!pf || r.patient_id === pf) && (!tf || r.question_type === tf) && (!ff || r.flags.length)
    && (!vf || (vf === 'none' ? !verdicts[r.qid].verdict : verdicts[r.qid].verdict === vf)));
  document.getElementById('list').innerHTML = rows.map(card).join('') || '<p class="hint">Nothing matches the filters.</p>';
  progress();
}
function progress() {
  const done = Object.values(verdicts).filter(v => v.verdict).length;
  const bad = Object.values(verdicts).filter(v => v.verdict === 'problem').length;
  document.getElementById('progress').textContent = `${done} of ${D.qa.length} reviewed · ${bad} problem${bad === 1 ? '' : 's'}`;
}
function showRecord(el) {
  document.querySelectorAll('.cite.on').forEach(c => c.classList.remove('on')); el.classList.add('on');
  const t = el.dataset.type, id = el.dataset.id, r = D.qa.find(x => x.qid === el.dataset.qid);
  const texts = D.seeds[r.seed_id].records.filter(rec => rec.cite.includes(t + '/' + id)).map(rec => rec.text);
  const chunks = Object.entries(r.gold.gold_chunks).filter(([c, ids]) => ids.includes(id)).map(([c]) => c);
  const raw = D.resources[id];
  document.getElementById('panel').innerHTML = `<h2>${t}/${id}</h2>
   <p><a href="${D.hapi}/${t}/${id}" target="_blank" rel="noopener">Open in HAPI</a> <span class="hint">(needs the patient loaded into the local HAPI)</span></p>
   <p class="hint">What the LLM saw for this record:</p>${texts.map(x => `<pre>${esc(x)}</pre>`).join('') || '<p class="hint">(not in the seed)</p>'}
   <p class="hint">Search-index chunks that hold it: ${chunks.map(esc).join(', ') || 'none'}</p>
   <p class="hint">Raw FHIR:</p><pre>${raw ? esc(JSON.stringify(raw, null, 2)) : '(a reading inside a history; open it in HAPI)'}</pre>`;
}
document.getElementById('list').addEventListener('click', e => {
  if (e.target.classList.contains('cite')) return showRecord(e.target);
  const b = e.target.closest('.tools button'); if (!b) return;
  const qid = b.parentElement.dataset.qid, v = verdicts[qid];
  v.verdict = v.verdict === b.dataset.v ? '' : b.dataset.v; store.set(qid, v);
  const c = document.getElementById('c-' + qid); c.outerHTML = card(D.qa.find(r => r.qid === qid)); progress();
});
document.getElementById('list').addEventListener('input', e => {
  if (e.target.tagName !== 'TEXTAREA') return;
  const qid = e.target.parentElement.dataset.qid; verdicts[qid].note = e.target.value; store.set(qid, verdicts[qid]);
});
['f-patient', 'f-type', 'f-verdict', 'f-flagged'].forEach(id => document.getElementById(id).addEventListener('change', render));
document.getElementById('export').addEventListener('click', () => {
  const out = {file: D.title, exported: new Date().toISOString(), verdicts: Object.fromEntries(
    D.qa.map(r => [r.qid, {...verdicts[r.qid], question: r.question}]))};
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([JSON.stringify(out, null, 2)], {type: 'application/json'}));
  a.download = D.title.replace(/\.jsonl$/, '') + '-verdicts.json'; a.click();
});
render();
</script></body></html>
"""

if __name__ == "__main__":
    main()
