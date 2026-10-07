# MAP Data

This document describes the data MAP uses: where it comes from, what it contains, which parts we keep, and the quality issues we found. It covers the synthetic Synthea dataset, which is the only data used in our public deployment and demo. MIMIC-IV is planned as a second source; see [MIMIC-IV (planned)](#mimic-iv-planned).

All numbers below come from running [`scripts/explore_synthea.py`](../scripts/explore_synthea.py) on the dataset produced by [`scripts/generate_synthea.sh`](../scripts/generate_synthea.sh).

## Source

**Synthea** ([synthea.mitre.org](https://synthea.mitre.org/)) is an open-source generator of realistic but fictional patient records, maintained by MITRE. It simulates each patient's life from birth, including visits, diagnoses, lab tests, prescriptions, and clinical notes, and exports the result as **FHIR R4** JSON. FHIR is the standard that U.S. patient-access APIs use, so this is the format real patient records would arrive in.

We generate the data ourselves rather than downloading a pre-made set, so that the dataset is reproducible and we control its size and composition.

### Reproducing the dataset

Requires Java 17+.

```bash
./scripts/generate_synthea.sh
```

The script downloads Synthea and writes the output to `data/synthea/`. `data/` is git-ignored: data is never committed. Every setting is pinned, so anyone who runs the script gets byte-identical patient files.

| Setting | Value | Reason |
|---|---|---|
| Synthea version | v4.0.0 | Latest stable release |
| Population | 50 living patients (56 generated) | Synthea also keeps patients who die during the simulation; 6 did |
| Seed / clinician seed | 42 / 42 | Same patients on every run |
| Reference date | 2026-10-01 | Synthea treats this as "today". Without it, every date shifts depending on when the script runs. |
| Age range | 30–80 | Adults have years of labs and vitals, which longitudinal questions need |
| Location | Massachusetts | Synthea's default |
| History kept | 10 years (Synthea default) | See the note under [Data quality](#data-quality-concerns) |

To change any setting, override it with an environment variable, e.g. `POPULATION=200 ./scripts/generate_synthea.sh`.

To re-run the profile: `uv run python scripts/explore_synthea.py`.

## Description

The output is **one JSON file per patient** (0.7–61 MB, 320 MB total), plus two shared files that are not patients:

```
data/synthea/fhir/
├── <Given>_<Family>_<uuid>.json      × 56   one FHIR Bundle per patient
├── hospitalInformation<ts>.json             hospitals and clinics
└── practitionerInformation<ts>.json         doctors
```

Synthea appends digits to every name (e.g. `Clarinda196`) so the records can't be mistaken for real people.

Each file is a FHIR **Bundle**: a list of **resources**, where each resource is one fact about the patient. Every resource has a unique `id`, and every resource except `Patient` points to its patient through a reference. A lab result looks like this (trimmed):

```json
{
  "resourceType": "Observation",
  "id": "922fb35e-148d-9e82-6b5f-3325ed9623da",
  "category": [{"coding": [{"code": "laboratory"}]}],
  "code": {"coding": [{"system": "http://loinc.org", "code": "18262-6",
                       "display": "Cholesterol in LDL [Mass/volume] in Serum or Plasma by Direct assay"}]},
  "subject": {"reference": "urn:uuid:922fb35e-148d-9e82-7e65-bfa05e3b3515"},
  "effectiveDateTime": "2018-06-04T12:07:09-04:00",
  "valueQuantity": {"value": 105.01, "unit": "mg/dL"}
}
```

The data is mostly **structured time series**: coded, dated, numeric records. The one unstructured part is a short **clinical note** per visit.

### Contents across all 56 patients

| Resource type | Count | % of bytes | What it is | Kept? |
|---|---:|---:|---|---|
| Observation | 54,984 | 25.9% | Lab results, vital signs, survey answers, smoking status | **Yes** |
| DiagnosticReport | 10,595 | 10.4% | Groups lab results; 41% also carry a copy of the visit note | Not for now (see below) |
| ExplanationOfBenefit | 10,278 | 31.7% | Insurance billing | No |
| Claim | 10,278 | 9.3% | Insurance billing | No |
| Procedure | 9,544 | 3.4% | Procedures and screenings | **Yes** |
| MedicationRequest | 5,895 | 3.2% | Prescriptions | **Yes** |
| Encounter | 4,383 | 3.2% | Visits | **Yes** |
| DocumentReference | 4,383 | 7.0% | Clinical notes, one per visit | **Yes** (the notes) |
| Condition | 3,078 | 1.4% | Diagnoses and findings | **Yes** |
| Immunization | 703 | 0.2% | Vaccines | **Yes** |
| Medication | 627 | 0.1% | Drug details referenced by some prescriptions | Used to resolve drug names |
| MedicationAdministration | 627 | 0.2% | In-clinic drug administration | Not for now |
| SupplyDelivery, CareTeam, CarePlan, ImagingStudy, Device | 1,131 | 0.6% | Supplies, care teams, care plans, imaging, devices | Not for now |
| AllergyIntolerance | 65 | 0.0% | Allergies | **Yes** |
| Patient | 56 | 0.1% | Demographics | **Yes** |
| Provenance | 56 | 3.2% | Record-keeping metadata | No |

Skipping billing and provenance removes about 44% of the raw volume. None of it answers a question a patient would ask about their health.

## Key attributes

These are the fields MAP relies on, per resource type.

| Resource | Fields we use | Notes |
|---|---|---|
| All | `id`, `resourceType`, patient reference (`subject` or `patient`) | `id` is what every claim in an answer cites |
| Patient | `name`, `birthDate`, `gender`, `deceasedDateTime` | |
| Observation | `code` (LOINC), `category`, `effectiveDateTime`, `valueQuantity` / `valueCodeableConcept` / `component` | Category: laboratory 75%, vital-signs 16%, survey 7%, social-history 2% |
| Condition | `code` (SNOMED CT), `clinicalStatus`, `onsetDateTime`, `abatementDateTime` | 728 active, 2,350 resolved |
| MedicationRequest | `medicationCodeableConcept` or `medicationReference` (RxNorm), `status`, `authoredOn`, `reasonCode` / `reasonReference` | 221 active, 5,674 completed |
| Encounter | `type` (SNOMED CT), `class`, `period`, `reasonCode` | |
| Procedure | `code` (SNOMED CT), `performedPeriod`, `reasonReference` | |
| Immunization | `vaccineCode` (CVX), `occurrenceDateTime` | |
| AllergyIntolerance | `code`, `criticality`, `clinicalStatus`, `reaction` | |
| DocumentReference | `date`, `content[0].attachment.data` (base64 note text) | |

The standard codes (LOINC for lab tests, SNOMED CT for conditions and procedures, RxNorm for drugs) are what MedlinePlus Connect uses to look up plain-language explanations.

**Most frequent lab tests and vitals**: pain score, eGFR (kidney function), blood pressure, HbA1c, body weight, heart rate, respiratory rate, height, BMI, smoking status, glucose. LDL cholesterol is LOINC `18262-6`.

## Relevance to the project

- **Longitudinal history.** Most records fall between 2009 and 2026, so questions like "How has my LDL changed since 2022?" have real answers.
- **Exact ground truth.** Because the data is structured, the correct answer to a trend question can be computed directly from the records. This is what lets us score MAP's answers and test the veracity checker (see the SOW's evaluation plan).
- **Traceable IDs.** Every record has a stable `id`, which is what the veracity checker uses to confirm that each claim cites a real record belonging to the requesting patient.
- **Standard codes.** LOINC, SNOMED CT, and RxNorm codes map directly to MedlinePlus pages for plain-language explanations.
- **Same format as real data.** FHIR R4 is what patient-access APIs return, so the ingestion pipeline is not specific to Synthea.

## Data quality concerns

Synthea data is clean in the sense of being consistently formatted. The issues below are about **structure and realism**, and each one shapes how we ingest the data.

| Issue | What we found | How we handle it |
|---|---|---|
| **Billing noise** | `Claim` + `ExplanationOfBenefit` are 41% of all bytes | Skipped at ingestion |
| **Duplicate notes** | Every note appears twice: in a `DocumentReference` and, word for word, in a `DiagnosticReport` (all 4,383 checked) | Embed only the `DocumentReference` copy, so search results don't return each note twice |
| **Thin notes** | Notes are templated: chief complaint, the full list of past conditions, social history, medications. The "Assessment and Plan" section is always empty. Median length is 1,611 characters. | Expected (the SOW notes Synthea's limited narrative content). The structured data carries most answers. RAG will need MedlinePlus content to show its value, and MIMIC-IV notes to be stress-tested. |
| **Several value shapes** | Observations store values as a number (73%), a code (22%, e.g. "Never smoked"), or **components** (4%: blood pressure holds systolic and diastolic in one record) | The loader stores every number as its own row, so blood pressure becomes two values that both cite the same record `id` |
| **No reference ranges** | Lab results carry no `referenceRange` or `interpretation` field, so the record itself never says whether a value is high or low | Health Math uses a small lookup table of standard ranges for common tests, and cites its source |
| **Decimal precision** | Values like LDL = 105.01 mg/dL | The veracity checker needs a rounding rule so that "105 mg/dL" isn't flagged as a mismatch |
| **Indirect drug names** | 10% of prescriptions don't contain the drug name; they point to a separate `Medication` resource | The loader resolves the reference within the same bundle |
| **Social findings mixed with diagnoses** | Of 3,078 conditions, only 642 are labeled "(disorder)". Most are social "(finding)"s such as "Full-time employment" or "Stress". | Keep the label so the app can show actual diagnoses first |
| **Reference format** | Patient references look like `urn:uuid:<id>`; practitioner references use a search form, `Practitioner?identifier=...` | Strip the `urn:uuid:` prefix to get the patient id |
| **Date field varies by type** | `effectiveDateTime` (Observation), `onsetDateTime` (Condition), `authoredOn` (MedicationRequest), `period.start` (Encounter), `performedPeriod.start` (Procedure), `occurrenceDateTime` (Immunization), `date` (DocumentReference) | The loader maps each type's date into one column. All dates carry time zones. |
| **History window is not a hard cutoff** | Despite the 10-year setting, a few records go back to 1948. The bulk is 2009–2026. | No action needed; noted so nobody assumes all data is recent |
| **Extreme outliers** | Two deceased dialysis patients are 60 MB each with 300+ lab days, against a median of 2.6 MB and 8 lab days | Kept in the data; not used as demo patients |
| **Names inside records** | Visit records repeat the patient's name (`subject.display`) | Harmless for synthetic data. The same pattern in real data is personal information that must never reach another patient. |

## Demo patients

Patients chosen to exercise the main use cases. All are living.

| Patient | Good for |
|---|---|
| Clarinda196, Dian810, Ezekiel373, Jamar151, Rosario163, Marcelino726 | Lab trends: 10–15 LDL results each |
| Benedict104, Sharyn437 | "Summarize my history": long, rich records (160 and 138 lab days) |

Avoid Jaime666 and Renaldo199 for demos: they are the deceased dialysis outliers above.

## Storage

Ingestion keeps the resource types marked **Yes** above and writes them to Postgres (with the pgvector extension). Besides a `patients` table, there are three tables:

| Table | One row per | Used by |
|---|---|---|
| `fhir_resources` | Kept FHIR resource, with common fields extracted and the full original JSON preserved | Retrieval and the veracity checker's ID lookups |
| `measurements` | Numeric value (blood pressure contributes two rows citing one resource) | Health Math: trends, averages, comparisons |
| `chunks` | Text chunk plus its embedding (visit notes now, MedlinePlus pages later) | RAG semantic search |

Every row carries the patient id, so each query can be restricted to the requesting patient. The database also rejects any measurement or note chunk whose patient id doesn't match the record it came from, so a loader bug can't file one patient's data under another. Deleting a patient deletes all of their data. The schema is defined in [`db/schema.sql`](../db/schema.sql). It is safe to run repeatedly; Docker applies it to a fresh local database automatically.

## MIMIC-IV (planned)

MIMIC-IV and MIMIC-IV-Note (de-identified hospital records and about 330,000 discharge summaries from Beth Israel Deaconess Medical Center) will stress-test chunking, retrieval, and the veracity checker on real clinical writing. Access through PhysioNet is pending. Its constraints, from the SOW:

- **Never** committed, shared, or shown individually. Only aggregate metrics may be reported.
- LLM and embedding calls on it go only through Vertex AI with zero data retention.
- It covers hospital and emergency stays only, so it can't test long-term outpatient questions.
- Its relational tables need converting into the same FHIR-based pipeline.
