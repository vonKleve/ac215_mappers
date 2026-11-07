# Tier 2 citation checks on small answers written by hand.
import json

from map_evaluation.citations import citations, record_ids, score_citations

# One patient's record: two LDL readings and a condition
RECORD = frozenset({"Observation/ldl-1", "Observation/ldl-2", "Condition/htn"})
GOLD = frozenset({"ldl-1", "ldl-2"})


def test_finds_citations_in_answer_order_without_repeats():
    answer = "LDL was 88 [Observation/ldl-1], then 90 [Observation/ldl-2]. See [Observation/ldl-1]."
    assert citations(answer) == ["Observation/ldl-1", "Observation/ldl-2"]


def test_finds_several_references_in_one_bracket():
    assert citations("Two readings [Observation/ldl-1, Observation/ldl-2].") == [
        "Observation/ldl-1", "Observation/ldl-2"]


def test_ignores_brackets_without_a_reference():
    # Footnotes, notes and markdown links are not citations
    assert citations("See note [1], [this is important] and [the guide](https://example.org/a/b).") == []


def test_all_valid_citations_of_all_gold():
    scores = score_citations("88 [Observation/ldl-1] and 90 [Observation/ldl-2]", RECORD, GOLD)
    assert scores.invalid == []
    assert scores.validity == 1.0
    assert scores.gold_recall == 1.0


def test_made_up_or_other_patient_id_is_invalid():
    scores = score_citations("88 [Observation/ldl-1] and 95 [Observation/someone-else]", RECORD, GOLD)
    assert scores.invalid == ["Observation/someone-else"]
    assert scores.validity == 0.5
    assert scores.gold_recall == 0.5


def test_right_id_with_wrong_type_is_invalid_and_not_gold():
    # The ID exists, but as an Observation: citing it as a Condition is wrong
    scores = score_citations("Your LDL [Condition/ldl-1]", RECORD, GOLD)
    assert scores.invalid == ["Condition/ldl-1"]
    assert scores.gold_cited == 0


def test_answer_without_citations():
    scores = score_citations("Your LDL was 88.", RECORD, GOLD)
    assert scores.cited == []
    assert scores.validity is None      # nothing cited, so nothing to be valid
    assert scores.gold_recall == 0.0    # but the gold was not cited


def test_question_without_gold():
    # not_in_record and decline questions have no gold IDs
    scores = score_citations("I couldn't find any allergies in your record.", RECORD, frozenset())
    assert scores.gold_recall is None


def test_record_ids_leave_out_types_map_does_not_load(tmp_path):
    bundle = {"entry": [{"resource": {"resourceType": "Observation", "id": "ldl-1"}},
                        {"resource": {"resourceType": "Claim", "id": "bill-1"}},
                        {"resource": {"resourceType": "Provenance", "id": "audit-1"}}]}
    path = tmp_path / "patient.json"
    path.write_text(json.dumps(bundle), encoding="utf-8")
    assert record_ids(path) == frozenset({"Observation/ldl-1"})
