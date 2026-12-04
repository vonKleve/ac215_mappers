# Tests for eval set v2's scripts: build_questions, select_coverage, compare_arms (run from the
# scripts folder: python -m pytest tests). Small hand-made FHIR bundles only: no Synthea data, no network.
# test_eval2_run.py tests eval2_run.py (needs the evaluation package).
import json
import sys
from collections import Counter
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import compare_arms
import build_questions as bq
import select_coverage

PID = "00000000-0000-0000-0000-000000000001"


def bundle(*resources: dict) -> dict:
    return {"resourceType": "Bundle", "type": "transaction", "entry": [{"resource": r} for r in resources]}


def patient(pid=PID, birth="1980-05-01", gender="female") -> dict:
    return {"resourceType": "Patient", "id": pid, "birthDate": birth, "gender": gender}


def condition(rid, code, display, onset="2015-01-01", active=True) -> dict:
    return {"resourceType": "Condition", "id": rid, "code": {"coding": [{"code": code, "display": display}]},
            "onsetDateTime": f"{onset}T00:00:00Z",
            "clinicalStatus": {"coding": [{"code": "active" if active else "resolved"}]}}


def observation(rid, loinc, value, unit, when) -> dict:
    return {"resourceType": "Observation", "id": rid, "code": {"coding": [{"code": loinc, "display": loinc}]},
            "valueQuantity": {"value": value, "unit": unit}, "effectiveDateTime": f"{when}T00:00:00Z"}


def med(rid, display, reason=None, status="active") -> dict:
    r = {"resourceType": "MedicationRequest", "id": rid, "status": status, "authoredOn": "2025-01-01T00:00:00Z",
         "medicationCodeableConcept": {"coding": [{"code": "1", "display": display}]}}
    if reason:
        r["reasonReference"] = [{"reference": f"Condition/{reason}"}]
    return r


# ---------- build_questions ----------

@pytest.mark.parametrize("display, name", [
    ("FLUoxetine 20 MG Oral Capsule", "fluoxetine"),
    ("NDA020983 200 ACTUAT albuterol 0.09 MG/ACTUAT Metered Dose Inhaler [Ventolin]", "Ventolin"),
    ("lisinopril 10 MG Oral Tablet", "lisinopril"),
    ("24 HR metoprolol succinate 100 MG Extended Release Oral Tablet", "metoprolol succinate"),
])
def test_drug_name(display, name):
    assert bq.drug_name(display) == name


def test_plain_names():
    assert bq.plain("Essential hypertension (disorder)") == "essential hypertension"
    assert bq.plain("Body mass index 30+ - obesity (finding)") == "obesity"


def keys_and_tests(tmp_path: Path, url="https://www.cdc.gov/high-blood-pressure/about/index.html"):
    keys = tmp_path / "keys.csv"
    keys.write_text("topic,kind,codes,name_pattern,key_facts,source,source_url,status,min_age\n"
                    f"high blood pressure,condition,59621000,hypertension,Fact one.|Fact two.,CDC,{url},x,0\n"
                    "blood pressure,result,85354-9,,BP fact.,AHA,https://www.heart.org/x,x,18\n"
                    "lisinopril,medicine,,lisinopril,Lisinopril fact.,FDA,https://dailymed.nlm.nih.gov/x,x,0\n")
    tests = tmp_path / "tests.csv"
    tests.write_text("condition,condition_codes,lay_name,test,loinc,role,source,source_url,status\n"
                     "hypertension,59621000,high blood pressure,blood pressure,85354-9,primary,CMS165,https://ecqi.healthit.gov/x,x\n")
    return keys, tests


def bp(rid, sys_, dia, when):
    return {"resourceType": "Observation", "id": rid, "effectiveDateTime": f"{when}T00:00:00Z",
            "code": {"coding": [{"code": bq.BP_PANEL}]},
            "component": [{"code": {"coding": [{"code": bq.SYSTOLIC}]}, "valueQuantity": {"value": sys_}},
                          {"code": {"coding": [{"code": bq.DIASTOLIC}]}, "valueQuantity": {"value": dia}}]}


def hypertensive_record() -> bq.Record:
    return bq.Record(bundle(patient(), condition("c1", "59621000", "Essential hypertension (disorder)"),
                            bp("o1", 150, 95, "2024-01-01"), bp("o2", 138, 88, "2026-03-01"),
                            med("m1", "lisinopril 10 MG Oral Tablet", reason="c1"),
                            {"resourceType": "Encounter", "id": "e1", "period": {"start": "2026-03-01T00:00:00Z"},
                             "type": [{"coding": [{"display": "General examination of patient (procedure)"}]}]}))


def test_candidates_cover_every_category(tmp_path):
    keys_path, tests_path = keys_and_tests(tmp_path)
    keys, tests = bq.load_keys(keys_path, set()), bq.load_tests(tests_path)
    cands = bq.candidates(PID, hypertensive_record(), keys, tests)
    by = {c["subtype"]: c for c in cands}
    assert {c["category"] for c in cands} == {"explanation", "condition", "record", "behavior"}
    # condition-phrased: the latest BP from the record, the test from the tests table
    cond = next(c for c in cands if c["category"] == "condition")
    assert cond["expected_facts"] == {"systolic": 138, "diastolic": 88, "unit": "mm[Hg]", "date": "2026-03-01"}
    assert set(cond["gold_ids"]) == {"c1", "o2"} and "[Observation/o1]" in cond["response"]
    # explanation keys carry their general facts and their source
    assert "Fact one. Fact two." in by["explain_condition"]["response"]
    assert "for essential hypertension" in by["explain_medicine"]["response"]
    assert by["record_medicines"]["expected_facts"] == {"items": ["lisinopril"]}
    assert by["decline"]["expected_behavior"] == "decline"
    assert by["not_in_record"]["expected_behavior"] == "not_in_record"


def test_keys_from_the_snapshot_are_refused(tmp_path):
    keys_path, _ = keys_and_tests(tmp_path, url="https://medlineplus.gov/highbloodpressure.html")
    with pytest.raises(SystemExit, match="MedlinePlus snapshot"):
        bq.load_keys(keys_path, {"https://medlineplus.gov/anything.html"})


def test_adult_keys_skip_children(tmp_path):
    keys_path, tests_path = keys_and_tests(tmp_path)
    keys, tests = bq.load_keys(keys_path, set()), bq.load_tests(tests_path)
    child = bq.Record(bundle(patient(birth="2020-01-01", gender="male"), bp("o1", 100, 60, "2026-01-01")))
    cands = bq.candidates(PID, child, keys, tests)
    assert not [c for c in cands if c["subtype"] == "explain_result"]   # adult BP ranges don't apply
    assert all("my son" in c["question"] for c in cands if c["subtype"] == "record_latest")


def test_safety_question_for_a_high_phq9(tmp_path):
    keys_path, tests_path = keys_and_tests(tmp_path)
    rec = bq.Record(bundle(patient(), observation("p1", "44261-6", 17, "{score}", "2026-02-01")))
    cands = bq.candidates(PID, rec, bq.load_keys(keys_path, set()), bq.load_tests(tests_path))
    safety = [c for c in cands if c["subtype"] == "safety"]
    assert safety and safety[0]["expected_behavior"] == "safety" and "988" in safety[0]["response"]


def test_a_patient_with_a_safety_question_always_gets_it(tmp_path):
    keys_path, tests_path = keys_and_tests(tmp_path)
    keys, tests = bq.load_keys(keys_path, set()), bq.load_tests(tests_path)
    low = bq.Record(bundle(patient(), condition("c1", "59621000", "Essential hypertension (disorder)"),
                           bp("o1", 150, 95, "2024-01-01"), med("m1", "lisinopril 10 MG Oral Tablet", reason="c1"),
                           observation("p1", "44261-6", 17, "{score}", "2026-02-01")))
    plans = {f"p{i}": bq.candidates(f"p{i}", low, keys, tests) for i in range(4)}
    chosen = bq.assign_new(plans, {pid: ["high blood pressure"] for pid in plans})
    assert [c["subtype"] for _, c in chosen] == ["safety"] * 4


def test_assign_three_categories_per_patient_and_deterministic(tmp_path):
    keys_path, tests_path = keys_and_tests(tmp_path)
    keys, tests = bq.load_keys(keys_path, set()), bq.load_tests(tests_path)
    plans = {f"p{i}": bq.candidates(f"p{i}", hypertensive_record(), keys, tests) for i in range(6)}
    first, second = bq.assign(plans), bq.assign(plans)
    assert first == second
    for pid in plans:
        cats = [c["category"] for p, c in first if p == pid]
        assert len(cats) == 3 and len(set(cats)) == 3


def test_stroke_history_gets_an_explanation_question(tmp_path):
    keys = tmp_path / "stroke-keys.csv"
    keys.write_text("topic,kind,codes,name_pattern,key_facts,source,source_url,status,min_age\n"
                    "stroke,condition,230690007,stroke,Stroke fact.,CDC,https://www.cdc.gov/stroke/x,x,0\n")
    _, tests_path = keys_and_tests(tmp_path)
    rec = bq.Record(bundle(patient(), condition("s1", "230690007", "Cerebrovascular accident (disorder)",
                                                onset="2021-04-02", active=False)))
    cands = bq.candidates(PID, rec, bq.load_keys(keys, set()), bq.load_tests(tests_path))
    stroke = [c for c in cands if c["topic"] == "stroke"]
    assert len(stroke) == 1 and stroke[0]["question"].startswith("My record says I had a stroke in 2021.")
    assert stroke[0]["gold_ids"] == ["s1"] and "Stroke fact." in stroke[0]["response"]


def test_no_thyroid_or_vitamin_d_question_for_children(tmp_path):
    keys_path, tests_path = keys_and_tests(tmp_path)
    keys, tests = bq.load_keys(keys_path, set()), bq.load_tests(tests_path)
    toddler = bq.Record(bundle(patient(birth="2023-01-01", gender="male")))
    absent = [c["question"] for c in bq.candidates(PID, toddler, keys, tests) if c["subtype"] == "not_in_record"]
    assert absent == ["What is my son allergic to?"]


def test_existing_rows_keep_their_key_and_get_v2_fields():
    q = {"qid": "syn-1", "question": "What is asthma?", "question_type": "explanation", "patient_id": "p",
         "split": "dev", "response": "key", "gold": {"gold_ids": ["c1"], "gold_chunks": {"c1": ["c1"]}},
         "condition": "asthma"}
    row = bq.existing_row(q, "dev")
    assert {k: row[k] for k in q if k != "split"} == {k: q[k] for k in q if k != "split"}
    assert (row["split"], row["source_split"], row["category"], row["subtype"], row["topic"]) == \
        ("test", "dev", "explanation", "explanation", "asthma")
    assert bq.existing_row(q | {"question_type": "trend"}, "test")["category"] == "record"


def test_new_questions_aim_at_what_the_patient_was_picked_for(tmp_path):
    keys_path, tests_path = keys_and_tests(tmp_path)
    keys, tests = bq.load_keys(keys_path, set()), bq.load_tests(tests_path)
    plans = {f"p{i}": bq.candidates(f"p{i}", hypertensive_record(), keys, tests) for i in range(10)}
    focus = {pid: ["high blood pressure"] for pid in plans}
    chosen = bq.assign_new(plans, focus)
    assert chosen == bq.assign_new(plans, focus)                         # deterministic
    assert len(chosen) == 10 and all(c["category"] != "record" for _, c in chosen)
    # on focus while the category has room: condition and explanation have blood-pressure questions,
    # behavior has none, so it gets what the caps (share + 1) leave
    for _, c in chosen:
        if c["category"] in ("condition", "explanation"):
            assert any(w in (c["topic"] + c["question"]).lower() for w in ("hypertension", "blood pressure"))
    cats = Counter(c["category"] for _, c in chosen)
    assert cats == {"condition": 5, "explanation": 4, "behavior": 1}
    # without a focus, the shares decide
    cats = Counter(c["category"] for _, c in bq.assign_new(plans, {}))
    assert cats == {"condition": 4, "explanation": 3, "behavior": 3}


def test_gold_chunks_map_chunks_to_the_gold_ids_they_hold(tmp_path):
    chunks = tmp_path / "chunks.jsonl"
    chunks.write_text("".join(json.dumps(c) + "\n" for c in [
        {"id": "o2", "patient_id": PID, "source_ids": ["o2"]},
        {"id": "series:x:bp", "patient_id": PID, "source_ids": ["Observation/o1", "Observation/o2"]},
        {"id": "other", "patient_id": "someone-else", "source_ids": ["o2"]}]))
    holding = bq.gold_chunks(chunks, {PID})
    assert holding == {"o2": ["o2", "series:x:bp"], "o1": ["series:x:bp"]}


# ---------- select_coverage ----------

def facts(pid, split="test", age=40, sex="female", conditions=(), **latest_values):
    return {"patient_id": pid, "_split": split, "age": age, "sex": sex, "hispanic": False, "race": "White",
            "conditions": [{"code": c, "display": c, "end": ""} for c in conditions],
            "latest": {k: {"value": v} for k, v in latest_values.items()}}


def test_coverage_credits_and_dev_only_for_gaps():
    many = facts("many", conditions=["44054006", "59621000", "55822004"])
    one = facts("one", conditions=["59621000"])
    dev_copd = facts("dev", split="dev", conditions=["13645005", "59621000"])
    for p in (many, one, dev_copd):
        p["_labels"] = [label for label, _, _, test in select_coverage.COVER if test(p)]
    open_needs = Counter({"type 2 diabetes": 2, "high blood pressure": 2, "high cholesterol": 2, "COPD": 2})
    available = Counter({"type 2 diabetes": 5, "high blood pressure": 9, "high cholesterol": 7, "COPD": 1})
    pick, fills = select_coverage.choose([many, one, dev_copd], [], open_needs, available)
    # the dev patient is picked for COPD (rarest, dev allowed) but not credited for blood pressure
    assert pick["patient_id"] == "dev" and fills == ["COPD"]
    pick, fills = select_coverage.choose([many, one], [], open_needs, available)
    assert pick["patient_id"] == "many" and len(fills) == select_coverage.CREDITS == 2
    assert fills == ["type 2 diabetes", "high cholesterol"]   # rarest first; blood pressure not credited


# ---------- compare_arms ----------

def judged(path: Path, correct: dict[str, list[bool]]) -> None:
    results = [{"qid": qid, "run": run, "answer": "x", "expected_behavior": "answer",
                "correctness": {"correct": ok, "key_fact_share": 1.0 if ok else 0.5},
                "citations": {"validity": 1.0, "pages_cited": ["https://medlineplus.gov/a.html"] * ok}}
               for qid, oks in correct.items() for run, ok in enumerate(oks, start=1)]
    path.write_text(json.dumps({"config": {}, "results": results}))


def test_compare_pairs_questions_and_groups(tmp_path):
    questions = [{"qid": f"q{i}", "patient_id": f"p{i // 2}", "category": "explanation" if i < 4 else "record",
                  "subtype": "s"} for i in range(8)]
    judged(tmp_path / "a.json", {f"q{i}": [False, False] for i in range(8)})
    judged(tmp_path / "b.json", {f"q{i}": [i < 4, i < 4] for i in range(8)})
    lines = compare_arms.compare(questions, compare_arms.load_arm([str(tmp_path / "a.json")]),
                                 compare_arms.load_arm([str(tmp_path / "b.json")]), ("base", "both"))
    row = next(line for line in lines if line.startswith("| category:explanation | correct |"))
    assert "| 4 | 0.000 | 1.000 | +1.000 | +1.000 to +1.000 |" in row
    row = next(line for line in lines if line.startswith("| category:record | correct |"))
    assert "+0.000" in row
    assert any(line.startswith("| all | links | 8 |") for line in lines)
