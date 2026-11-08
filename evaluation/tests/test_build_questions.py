"""The question-set builder on a small hand-made record: templates, gold IDs and the patient split."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "build_questions", Path(__file__).resolve().parents[1] / "datasets" / "build_questions.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)

PID = "0000000a-patient"


def obs(rid: str, loinc: str, date: str) -> dict:
    return {"resourceType": "Observation", "id": rid, "code": {"coding": [{"code": loinc}]},
            "effectiveDateTime": date}


def condition(rid: str, snomed: str, status: str = "active") -> dict:
    return {"resourceType": "Condition", "id": rid, "code": {"coding": [{"code": snomed}]},
            "clinicalStatus": {"coding": [{"code": status}]}}


def record() -> list[dict]:
    return [
        obs("ldl-1", "18262-6", "2020-01-01"), obs("ldl-2", "18262-6", "2024-01-01"),
        obs("bmi-1", "39156-5", "2024-01-01"),
        condition("htn", "59621000"), condition("employed", "160903007"), condition("old", "195662009", "resolved"),
        {"resourceType": "MedicationRequest", "id": "med-active", "status": "active"},
        {"resourceType": "MedicationRequest", "id": "med-done", "status": "completed"},
        {"resourceType": "Immunization", "id": "flu-1", "vaccineCode": {"coding": [{"code": "140"}]},
         "occurrenceDateTime": "2022-10-01"},
        {"resourceType": "Immunization", "id": "flu-2", "vaccineCode": {"coding": [{"code": "140"}]},
         "occurrenceDateTime": "2023-10-01"},
    ]


def questions() -> tuple[dict[str, dict], list[dict]]:
    scored, absent = build.patient_questions({"id": PID}, record())
    return {q["qid"]: q for q in scored}, absent


def test_latest_and_trend_gold_come_from_the_record() -> None:
    scored, _ = questions()

    assert scored["0000000a-latest-ldl-1"]["gold_ids"] == ["ldl-2"]
    assert scored["0000000a-trend-ldl-1"]["gold_ids"] == ["ldl-1", "ldl-2"]
    assert scored["0000000a-latest-bmi-1"]["gold_ids"] == ["bmi-1"]


def test_a_single_reading_gets_no_trend_question() -> None:
    scored, _ = questions()

    assert "0000000a-trend-bmi-1" not in scored


def test_current_lists_keep_active_records_and_drop_social_history() -> None:
    scored, _ = questions()

    assert scored["0000000a-current-conditions-1"]["gold_ids"] == ["htn"]
    assert scored["0000000a-current-medicines-1"]["gold_ids"] == ["med-active"]
    assert scored["0000000a-current-medicines-2"]["question"] != scored["0000000a-current-medicines-1"]["question"]


def test_event_gold_is_the_latest_one() -> None:
    scored, _ = questions()

    assert scored["0000000a-flu_shot-1"]["gold_ids"] == ["flu-2"]
    assert "0000000a-covid_vaccine-1" not in scored


def test_missing_records_become_not_in_record_questions() -> None:
    _, absent = questions()

    assert {q["qid"] for q in absent} == {"0000000a-no-hba1c", "0000000a-no-allergies"}
    assert all(q["question_type"] == "not_in_record" for q in absent)


def test_latest_keeps_every_reading_on_the_last_date() -> None:
    rows = [{"id": "a", "d": "2024-01-01"}, {"id": "b", "d": "2024-01-01"}, {"id": "c", "d": "2023-01-01"}]

    assert build.latest(rows, "d") == ["a", "b"]


def test_split_keeps_pinned_patients_and_fills_test_by_size_band(monkeypatch) -> None:
    monkeypatch.setattr(build, "PINNED_SPLIT", {"p00": "dev", "p01": "test", "p02": "test"})
    sizes = {f"p{i:02}": i for i in range(20)}

    split = build.split_patients(sizes)

    assert (split["p00"], split["p01"], split["p02"]) == ("dev", "test", "test")
    test = sorted(pid for pid, s in split.items() if s == "test")
    assert len(test) == build.TEST_PATIENTS
    assert split == build.split_patients(sizes)
    rest = sorted(pid for pid in sizes if pid not in ("p00", "p01", "p02"))
    bands = [rest[round(i * 17 / 4):round((i + 1) * 17 / 4)] for i in range(4)]
    assert all(len(set(band) & set(test)) == 1 for band in bands)


def test_pinned_patients_missing_from_the_data_are_ignored(monkeypatch) -> None:
    monkeypatch.setattr(build, "PINNED_SPLIT", {"elsewhere": "test"})

    split = build.split_patients({f"p{i:02}": i for i in range(20)})

    assert "elsewhere" not in split
    assert sum(s == "test" for s in split.values()) == build.TEST_PATIENTS
