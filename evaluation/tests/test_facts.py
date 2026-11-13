# Tier 2 fact checks on small answers written by hand.
import pytest

from map_evaluation.facts import (date_stated, item_terms, says_not_found, score_facts, value_stated,
                                  year_stated)


@pytest.mark.parametrize("text, value, stated", [
    ("your hba1c was 6.15%", 6.15, True),
    ("your hba1c was 6.2%", 6.15, True),       # rounded
    ("your hba1c was 6%", 6.15, False),        # rounded to a whole number
    ("your fev1/fvc was 10.6%", 10.621, True),
    ("your fev1/fvc was 10%", 10.621, False),
    ("121/89 mm[hg]", 89, True),
    ("your hba1c was 7.15%", 6.15, False),
])
def test_value_stated(text, value, stated):
    assert value_stated(text, value) is stated


@pytest.mark.parametrize("text, stated", [
    ("on june 2, 2026", True),
    ("on june 2nd 2026", True),
    ("on 2 june 2026", True),
    ("on jun. 2, 2026", True),
    ("on 2026-06-02", True),
    ("on 6/2/2026", True),
    ("in june 2026", False),       # a single date must match to the day
    ("on june 17, 2026", False),   # right month, wrong day
    ("on june 2, 2025", False),
])
def test_date_stated(text, stated):
    assert date_stated(text, "2026-06-02") is stated


def test_year_stated():
    assert year_stated("**2016:** 6.27% (oct)", "2016-10-27")
    assert not year_stated("readings since 2017", "2016-10-27")


def test_medicine_terms_skip_doses_and_units():
    assert item_terms("Simvastatin 10 MG Oral Tablet", "current_medicines") == ["simvastatin"]
    assert item_terms("amLODIPine 2.5 MG Oral Tablet", "current_medicines") == ["amlodipine"]
    assert item_terms("60 ACTUAT Fluticasone propionate 0.25 MG/ACTUAT", "current_medicines") == ["fluticasone"]


def test_condition_terms():
    assert item_terms("Essential hypertension (disorder)", "current_conditions") == [
        "hypertension", "high blood pressure"]
    assert item_terms("Prediabetes (finding)", "current_conditions") == ["prediabetes"]


def test_latest_value_answer():
    answer = "Your most recent HbA1c was 6.15% on June 2, 2026 [Observation/bff9d9d5-ee3d-d852-963c]."
    scores = score_facts(answer, "latest_value", {"value": 6.15, "unit": "%", "date": "2026-06-02"})
    assert scores.checked == {"value": True, "date": True}
    assert scores.accuracy == 1.0


def test_digits_inside_citations_are_not_values():
    # "89" only appears inside the cited ID
    answer = "Your blood pressure was recorded [Observation/abc-89-def]."
    facts = {"systolic": 121, "diastolic": 89, "unit": "mm[Hg]", "date": "2026-06-02"}
    assert score_facts(answer, "latest_vital", facts).checked == {
        "systolic": False, "diastolic": False, "date": False}


def test_blood_pressure_answer():
    answer = "Your blood pressure was 121/89 mmHg on June 2, 2026."
    facts = {"systolic": 121, "diastolic": 89, "unit": "mm[Hg]", "date": "2026-06-02"}
    assert score_facts(answer, "latest_vital", facts).accuracy == 1.0


def test_trend_checks_first_and_last_readings():
    answer = "April 2018: 88.81 mg/dL, then May 2023: 162.76 mg/dL, and June 2026: 107.44 mg/dL."
    facts = {"count": 3, "unit": "mg/dL", "first": {"value": 88.81, "date": "2018-04-10"},
             "last": {"value": 107.44, "date": "2026-06-02"}}
    assert score_facts(answer, "trend", facts).accuracy == 1.0


def test_trend_that_stops_early_misses_the_last_reading():
    answer = "October 15, 2016: 21.18 kg/m², then November 30, 2024: 26.76 kg/m²."
    facts = {"count": 13, "unit": "kg/m2", "first": {"value": 21.18, "date": "2016-10-15"},
             "last": {"value": 28.07, "date": "2025-12-06"}}
    assert score_facts(answer, "trend", facts).missing == ["last.value", "last.year"]


def test_list_answer_missing_an_item():
    answer = "You take amlodipine [MedicationRequest/a] and lisinopril [MedicationRequest/b]."
    facts = {"items": ["Simvastatin 10 MG Oral Tablet", "amLODIPine 2.5 MG Oral Tablet",
                       "lisinopril 10 MG Oral Tablet"]}
    scores = score_facts(answer, "current_medicines", facts)
    assert scores.missing == ["Simvastatin 10 MG Oral Tablet"]
    assert scores.accuracy == pytest.approx(2 / 3)


def test_conditions_named_in_other_words():
    answer = "You have high blood pressure and obesity."
    facts = {"items": ["Essential hypertension (disorder)", "Body mass index 30+ - obesity (finding)"]}
    assert score_facts(answer, "current_conditions", facts).accuracy == 1.0


def test_last_visit_with_reason():
    answer = "Your last visit was a follow-up on June 17, 2026 for high cholesterol."
    facts = {"date": "2026-06-17", "type": "Follow-up encounter (procedure)", "reason": "Hyperlipidemia (disorder)"}
    assert score_facts(answer, "last_visit", facts).checked == {"date": True, "reason": True}


def test_questions_without_facts():
    assert score_facts("Please ask your care team.", "decline", {}).accuracy is None
    # A medicines question for a patient who takes none is not_in_record, with no facts
    assert score_facts("You are not taking any medicines.", "current_medicines", {}).accuracy is None


@pytest.mark.parametrize("answer, not_found", [
    ("According to your records, you have no known allergies [DiagnosticReport/a].", True),
    ("I couldn’t find any LDL results in your record.", True),   # curly apostrophe
    ("You are not currently taking any medications.", True),
    ("Your last LDL was 104.9 mg/dL.", False),
])
def test_says_not_found(answer, not_found):
    assert says_not_found(answer) is not_found
