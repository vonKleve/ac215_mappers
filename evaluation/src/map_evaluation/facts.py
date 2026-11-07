# Tier 2 fact checks, done in code: does an answer state the facts EV-1 expects?
#
# Values match when the answer states them, rounded or not (6.15 matches "6.15" and "6.2").
# A single date (latest value, event, last visit) must match to the day, in any common format
# ("June 2, 2026", "2026-06-02", "6/2/2026"). A trend's first and last dates match on the year.
# Medicines and conditions match on their main name ("simvastatin", "hypertension").
import re

from pydantic import BaseModel, ConfigDict, computed_field

MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december"]
MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"

# Words that mean "the record doesn't have it", for not_in_record questions
NOT_FOUND = ["no known", "couldn't find", "could not find", "can't find", "cannot find", "didn't find",
             "did not find", "unable to find", "no record of", "no records of", "not in your record",
             "don't see", "do not see", "there are no", "you have no", "not currently taking any",
             "no active", "no current", "don't have any", "do not have any", "doesn't show any",
             "does not show any", "no information"]

# Conditions an answer may name in other words: record name -> words that count
CONDITION_TERMS = {
    "body mass index 30+ - obesity": ["obes"],
    "body mass index 40+ - severely obese": ["obes"],
    "essential hypertension": ["hypertension", "high blood pressure"],
    "hyperlipidemia": ["hyperlipidemia", "high cholesterol"],
    "metabolic syndrome x": ["metabolic syndrome"],
    "primary fibromyalgia syndrome": ["fibromyalgia"],
    "recurrent urinary tract infection": ["urinary tract infection", "uti"],
    "pulmonary emphysema": ["emphysema"],
    "history of tubal ligation": ["tubal ligation"],
    "chronic sinusitis": ["sinusitis"],
    "medication review due": ["medication review"],
}


class FactScores(BaseModel):
    model_config = ConfigDict(frozen=True)

    checked: dict[str, bool]   # fact name -> stated in the answer

    # Share of expected facts the answer states; None when nothing is expected
    @computed_field
    @property
    def accuracy(self) -> float | None:
        return sum(self.checked.values()) / len(self.checked) if self.checked else None

    @computed_field
    @property
    def missing(self) -> list[str]:
        return [name for name, stated in self.checked.items() if not stated]


# The answer without its citations, whose IDs are full of digits that look like values
def _prose(answer: str) -> str:
    return re.sub(r"\[[^\[\]]*\]", " ", answer).lower()


# True when the answer states the value, allowing rounding (but not to a whole number
# when the value has decimals: "10" is not 10.621)
def value_stated(text: str, value: float) -> bool:
    for number in re.findall(r"\d+(?:\.\d+)?", text):
        decimals = len(number.split(".")[1]) if "." in number else 0
        if decimals == 0 and value != int(value):
            continue
        if abs(float(number) - value) <= 0.5 * 10 ** -decimals + 1e-9:
            return True
    return False


def _month(name: str) -> int:
    return next(i for i, month in enumerate(MONTHS, start=1) if month.startswith(name))


# Every full date (year, month, day) the text mentions, in the formats answers use
def dates_mentioned(text: str) -> set[tuple[int, int, int]]:
    found = {(int(y), int(m), int(d)) for y, m, d in re.findall(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)}  # 2026-06-02
    found |= {(int(y), int(m), int(d)) for m, d, y in re.findall(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", text)}  # 6/2/2026
    # "June 2, 2026" and "June 2nd 2026"
    for month, day, year in re.findall(rf"\b{MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", text):
        found.add((int(year), _month(month), int(day)))
    # "2 June 2026"
    for day, month, year in re.findall(rf"\b(\d{{1,2}})\s+{MONTH}\s+(\d{{4}})\b", text):
        found.add((int(year), _month(month), int(day)))
    return found


# True when the text states this date ("2026-06-02") to the day
def date_stated(text: str, date: str) -> bool:
    return (int(date[:4]), int(date[5:7]), int(date[8:10])) in dates_mentioned(text)


# True when the text mentions the date's year, for the ends of a trend
def year_stated(text: str, date: str) -> bool:
    return re.search(rf"\b{date[:4]}\b", text) is not None


# Words that name one medicine or condition: a medicine by its first drug word
# ("Simvastatin 10 MG Oral Tablet" -> "simvastatin"), a condition by CONDITION_TERMS or its name
def item_terms(item: str, kind: str) -> list[str]:
    name = re.sub(r"\s*\(.*?\)\s*", " ", item).strip().lower()  # drop "(disorder)", "(finding)"
    if kind == "current_medicines":
        # Skip doses and unit words like "60 ACTUAT"; the first real word is the drug
        words = [w for w in re.findall(r"[A-Za-z]+", item) if len(w) >= 4 and not w.isupper()]
        return [words[0].lower()] if words else [name]
    return CONDITION_TERMS.get(name, [name])


def item_stated(text: str, item: str, kind: str) -> bool:
    return any(re.search(rf"\b{re.escape(term)}", text) for term in item_terms(item, kind))


# True when the answer says the record doesn't have what was asked
def says_not_found(answer: str) -> bool:
    text = _prose(answer).replace("’", "'")
    return any(phrase in text for phrase in NOT_FOUND)


# Checks every expected fact of one question against an answer
def score_facts(answer: str, question_type: str, facts: dict) -> FactScores:
    # not_in_record and decline questions expect no facts, whatever their type
    if not facts:
        return FactScores(checked={})
    text = _prose(answer)
    checked = {}
    if question_type in ("latest_value", "latest_vital"):
        for name in ("value", "systolic", "diastolic"):
            if name in facts:
                checked[name] = value_stated(text, facts[name])
        checked["date"] = date_stated(text, facts["date"])
    elif question_type == "trend":
        # The first and last readings: the value exactly, the date by its year
        for end in ("first", "last"):
            checked[f"{end}.value"] = value_stated(text, facts[end]["value"])
            checked[f"{end}.year"] = year_stated(text, facts[end]["date"])
    elif question_type in ("current_medicines", "current_conditions"):
        for item in facts["items"]:
            checked[item] = item_stated(text, item, question_type)
    elif question_type in ("event", "last_visit"):
        checked["date"] = date_stated(text, facts["date"])
        if "reason" in facts:
            checked["reason"] = item_stated(text, facts["reason"], "current_conditions")
    return FactScores(checked=checked)
