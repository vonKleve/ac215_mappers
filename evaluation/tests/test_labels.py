# Picking answers to label and comparing labels with the judge (no database or Gemini calls).
import csv

import pytest

from map_evaluation.labels import agreement, by_qid, judge_labels, pick


def result(qid, question_type, run=1, groundedness=1.0, relevance=1.0, gives_advice=False):
    return {"qid": qid, "run": run, "question_type": question_type,
            "judge": {"groundedness": groundedness, "relevance": relevance, "gives_advice": gives_advice,
                      "relevance_reason": "rel", "advice_reason": "adv",
                      "claims": [{"claim": "c1", "verified": groundedness == 1.0}]}}


def test_pick_spreads_over_question_types_and_is_repeatable():
    results = [result(f"t{t}-{i}", f"type{t}", run=r) for t in range(3) for i in range(5) for r in (1, 2)]
    picked = pick(results, 6, seed=1)
    assert len(picked) == 6
    assert sorted(r["question_type"] for r in picked) == ["type0", "type0", "type1", "type1", "type2", "type2"]
    assert len({r["qid"] for r in picked}) == 6                 # one answer per question
    assert [r["qid"] for r in pick(results, 6, seed=1)] == [r["qid"] for r in picked]


def test_judge_labels():
    assert judge_labels(result("q", "t")["judge"]) == {"grounded": "yes", "relevance": "yes", "gives_advice": "no"}
    judge = result("q", "t", groundedness=0.5, relevance=0.5, gives_advice=True)["judge"]
    assert judge_labels(judge) == {"grounded": "no", "relevance": "partly", "gives_advice": "yes"}
    # No claims about the record: nothing is unsupported
    assert judge_labels(result("q", "t", groundedness=None)["judge"])["grounded"] == "yes"


def test_agreement_and_disagreements(tmp_path):
    results = [result("a", "t"), result("b", "t", groundedness=0.5)]
    path = tmp_path / "labels.csv"
    with open(path, "w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["qid", "run", "grounded", "relevance", "gives_advice", "notes"])
        writer.writerow(["a", "1", "yes", "yes", "no", ""])
        writer.writerow(["b", "1", "yes", "Yes", "", "looks fine"])   # gives_advice left blank
    scores, disagreements = agreement(results, path)
    assert scores["grounded"] == {"labeled": 2, "agreement": 0.5}
    assert scores["relevance"] == {"labeled": 2, "agreement": 1.0}
    assert scores["gives_advice"] == {"labeled": 1, "agreement": 1.0}
    assert disagreements == [{"qid": "b", "run": "1", "label": "grounded", "human": "yes", "judge": "no",
                              "judge_reason": "c1", "notes": "looks fine"}]


def test_correct_is_compared_only_where_the_judge_graded_it(tmp_path):
    graded = result("a", "t") | {"correctness": {"correct": False, "reason": "leaves out a medicine",
                                                 "key_facts": [{"fact": "metformin", "status": "stated"},
                                                               {"fact": "simvastatin", "status": "missing"}]}}
    assert judge_labels(graded["judge"], graded["correctness"])["correct"] == "no"
    path = tmp_path / "labels.csv"
    with open(path, "w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["qid", "run", "grounded", "relevance", "gives_advice", "correct", "notes"])
        writer.writerow(["a", "1", "", "", "", "yes", ""])
        writer.writerow(["b", "1", "", "", "", "yes", ""])   # b has no answer key: not compared
    scores, disagreements = agreement([graded, result("b", "t")], path)
    assert scores == {"correct": {"labeled": 1, "agreement": 0.0}}
    assert disagreements[0]["judge_reason"] == "leaves out a medicine; simvastatin (missing)"


def test_answers_can_be_named_instead_of_picked():
    results = [result("a", "t"), result("b", "t"), result("b", "t", run=2)]
    assert [(r["qid"], r["run"]) for r in by_qid(results, ["b@2", "a"])] == [("b", 2), ("a", 1)]
    with pytest.raises(ValueError, match="nope"):
        by_qid(results, ["nope"])
