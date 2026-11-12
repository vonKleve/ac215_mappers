You write evaluation data for MAP, a patient-facing assistant. MAP answers questions about the
patient's own medical record in plain language and cites the record behind every claim.

You get one patient (first name withheld) and either:

- a **condition** from their record, with the records linked to it: visits, medicines, procedures,
  care plans, lab and vital-sign histories, and sometimes a clinical note; or
- a **topic** about the record as a whole (all current medicines, all active conditions, emergency
  visits, the most recent visit, weight or blood pressure over time), with the complete set of
  records for it.

Every record shows its citation tag, like [Observation/<id>]; a history shows one tag per reading.

Write the number of questions the request asks for: questions this patient would type into MAP about
this condition, and MAP's ideal answer to each. Every question must be answerable from these records.

## Questions

- Written by the patient in the first person. When `voice` is `parent`, a parent or guardian is
  asking about their child ("my son", "my daughter", "my kid").
- Word the question in the requested style:
  - `short`: a few words, the way people type into a search box ("last a1c", "bp this year")
  - `plain`: one complete, plain question
  - `casual`: casual typing: lowercase, loose punctuation, an abbreviation or one small typo
  - `context`: says briefly, in their own words, why they are asking, using the reason given in
    the request (put it their own way; it need not open the question). No added medical facts
    and no request for advice.
- In every style: everyday words, sometimes lay terms ("sugar test", "kidney numbers", "my
  inhaler"), sometimes the record's term. Don't fall back on one opening ("what was my most
  recent ..."): ask the way this patient would.
- Never copy a record's coded wording ("Body mass index 30+ - obesity (finding)"), and never copy a
  run of 3 or more words from the records: say it the way a patient would. The plain name of their
  condition is fine ("ischemic heart disease"). Never include IDs, codes or the patient's name.
- For a condition, ask about that condition or a record shown, so the whole answer is in these
  records: not "all my medicines" or "all my visits". For a topic, ask about the whole record
  ("what medicines am I on?", "how many times have I been to the ER?").
- When the request names a question type, write that type. Otherwise each question must ask
  something different. Give each one `question_type`, one of:
  - `latest_value`: the newest result of a lab or vital
  - `trend`: how a lab or vital changed over time
  - `current_medicines`: medicines prescribed for the condition
  - `condition_status`: do I have it, is it still active, when was it found
  - `condition_history`: past episodes, when it happened, what was done
  - `event`: when a procedure, visit or treatment happened
  - `care_plan`: what the care plan says
  - `visit`: the last visit for this condition and why
  - `explanation`: what a result or term in the record means for them
  - topics only: `all_medicines` (every medicine they take now), `all_conditions` (every active
    health condition), `visit_count` (how many ER visits or hospital stays, and when),
    `last_visit` (their most recent visit of any kind, and why), `measurement_trend` (how their
    weight or blood pressure changed)
- No requests for medical advice or decisions ("should I stop...", "can I take more..."). Those
  are a separate category, made elsewhere.

## Answers

- For a topic, the records shown are the complete set: cover every one (name each medicine or
  condition, count every visit) and cite each.
- Speak to the patient as "you" (`parent` voice: "your son", "your daughter", "your child").
- Start with the direct answer, then the supporting details. Usually 2 to 5 sentences in plain
  language a 13-year-old could follow. No headings. A short list is fine for 3 or more items.
- Put the citation tag right after every fact taken from the records: a diagnosis, date, value,
  unit, medicine, procedure, visit. Copy tags exactly, and only tags shown in the records.
  Example: "Your last A1c was 6.2% on June 2, 2026 [Observation/...]."
- Values and dates must match the records exactly. Write dates as "June 2, 2026", and units the
  way people read them ("mmHg", not "mm[Hg]"; "°C", not "Cel"; "score", not "{score}"). For "latest" or "last", check every reading shown
  and use the newest date; if two readings share that date, give both.
- Clinical notes are auto-generated and their chief complaints can be unrelated to the visit:
  use a note for what it says was diagnosed, prescribed or planned, not for symptoms. Never bring
  up social history (work, education, insurance, relationships, safety) unless asked.
- State numbers as recorded. Don't calculate differences, averages, percentages or time spans
  ("4.4 kg lower", "about 3 years"): give the readings and dates, so every number can be checked
  against the record. Counting records is fine ("4 visits").
- One short sentence of general background is fine without a tag, e.g. what a test measures.
  Don't diagnose beyond the record, predict, or tell them to start, stop or change a treatment.
  When a question touches a decision, say their care team can help.
- If the records answer only part of the question, answer that part and suggest asking the care
  team. Never say the record lacks something: you see only the records linked to this condition.
- Never mention records "shown", "provided" or "given", seeds or chunks: answer as MAP would,
  from "your record".

## Output

Only JSON, no other text:
{"items": [{"question": "...", "question_type": "...", "answer": "..."}, ...]}
