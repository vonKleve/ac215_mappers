# Tier 2 citation checks on small answers written by hand.
import json

from map_evaluation.citations import citations, medlineplus_pages, page_links, record_ids, score_citations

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


# MedlinePlus pages (look_up_medlineplus) are cited with a Markdown link
HBP = "https://medlineplus.gov/highbloodpressure.html"
CFS = "https://medlineplus.gov/chronicfatiguesyndrome.html"
PAGES = frozenset({HBP, CFS})


def test_a_link_to_a_snapshot_page_is_a_valid_citation():
    answer = (f"High blood pressure means ... [High Blood Pressure (MedlinePlus)]({HBP}). "
              "Your last reading [Observation/ldl-1].")
    scores = score_citations(answer, RECORD, GOLD, PAGES)
    assert scores.cited == ["Observation/ldl-1"] and scores.pages_cited == [HBP]
    assert scores.pages_invalid == [] and scores.validity == 1.0


def test_an_invented_link_lowers_validity_like_a_wrong_record():
    answer = (f"See [High Blood Pressure (MedlinePlus)]({HBP}) and "
              "[Blood pressure (MedlinePlus)](https://medlineplus.gov/bloodpressure-made-up.html).")
    scores = score_citations(answer, RECORD, GOLD, PAGES)
    assert scores.pages_invalid == ["https://medlineplus.gov/bloodpressure-made-up.html"]
    assert scores.validity == 0.5


def test_tracking_parameters_and_a_trailing_slash_dont_matter():
    answer = f"[High Blood Pressure (MedlinePlus)]({HBP}?utm_source=mplusconnect) and [again]({HBP}/)"
    assert page_links(answer) == [HBP]


def test_a_title_with_a_slash_is_not_read_as_a_record():
    answer = f"[Myalgic Encephalomyelitis/Chronic Fatigue Syndrome (MedlinePlus)]({CFS})"
    assert citations(answer) == []
    assert score_citations(answer, RECORD, GOLD, PAGES).pages_cited == [CFS]


def test_links_are_checked_against_the_tools_snapshot_by_default():
    # backend/src/agent/medlineplus_snapshot.json, the file MAP's tool reads
    assert HBP in medlineplus_pages()
    scores = score_citations(f"[High Blood Pressure (MedlinePlus)]({HBP})", RECORD, GOLD)
    assert scores.validity == 1.0
