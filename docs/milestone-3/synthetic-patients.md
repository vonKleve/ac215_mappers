# Evaluation data: synthetic Boston patients

The [synthetic question set](synthetic-questions.md) needs patients with full medical records. We
generated them with Synthea, an open-source patient simulator: `synthea-boston-1k`, 1,000 living
Boston patients (`dataset_v4`). This page covers how we made them, how we checked them, and how close
they are to Boston's real population.

Main results:

- 1,123 patients: 1,000 living and 123 who died during the simulation. 1,125 FHIR files (3.3 GB),
  each with a SHA-256 checksum in `manifest.json`; 949,967 chunks.
- One command makes the whole dataset, and every setting is pinned. No patient or record ID is
  shared with our other datasets.
- Close to Boston on who the patients are: every group Synthea models is within 6 points. Not on
  disease rates, which are Synthea's national defaults: almost no asthma, depression or smoking, and
  about 3 times Boston's rate of heart disease.

## Method

```mermaid
flowchart LR
    G["1. Generate<br>generate.sh + Synthea v4.0.0<br>location Boston, seed 215"] --> R["data/raw/synthea-boston-1k<br>1,125 FHIR files + manifest"]
    R --> C["2. Check<br>count, checksums, ID overlap"]
    C --> V["DVC<br>dataset_v4"]
    V --> K["Chunk<br>949,967 chunks"]
    K --> Q["Synthetic questions"]
    R --> B["3. Compare with Boston<br>Census, CDC PLACES"]
```

The key idea: the same command always gives the same files, and the manifest proves it. Anyone on
the team can regenerate the dataset, or pull it from DVC, and compare checksums.

## Step 1: generate

[`synthea/generate.sh`](../../synthea/generate.sh) runs Synthea with every setting pinned. It now
takes three options, so it can make datasets other than its default (`synthea-boston-v2`). Without
options it makes the default dataset exactly as before: we regenerated `synthea-boston-v2` and its
manifest matched byte for byte.

```bash
docker compose --profile seed build synthea-generator
docker compose --profile seed run --rm synthea-generator \
    --dataset synthea-boston-1k --population 1000 --seed 215
```

| Setting | Value | Why |
|---|---|---|
| Synthea version | v4.0.0 | Same generator for everyone |
| Location | Boston, Massachusetts | Who the patients are and where they live (below) |
| Population | 1,000 living | Synthea also keeps the 123 who died; the questions skip them |
| Seed | 215 | `synthea-boston-v1` and `-v2` use 42, so no patient appears in both |
| Reference and end date | 2026-10-01 | Ages and records stop on the same day, whenever you run it |
| Threads | 1 | With more, Synthea sometimes records a care-plan step twice |
| Time zone | America/New_York | Synthea's dates depend on the computer's time zone |

[`synthea/README.md`](../../synthea/README.md) explains each pin in more detail.

What the location does:

- **Who the patients are.** Synthea draws each patient's age, sex, race, ethnicity, income and
  education from a census table built into Synthea. Its Boston row uses Suffolk County's 2015 shares
  (Boston is 86% of the county; Chelsea, Revere and Winthrop are the rest).
- **Where they live and get care.** Boston addresses, and nearby hospitals and clinics.
- **Social needs.** Suffolk County rates for food insecurity, housing costs and unemployment, used by
  the social-needs screening at visits.

What it doesn't do: no Synthea disease module reads the location. Every patient goes through the
same national disease models, which vary by age, sex, race and income but not by place.

Output (git-ignored, versioned with DVC):

```
data/raw/synthea-boston-1k/
├── fhir/
│   ├── <patient-id>.json              one FHIR file per patient (1,123)
│   ├── hospitalInformation.json       shared: hospitals and clinics
│   └── practitionerInformation.json   shared: doctors
└── manifest.json                      settings + a SHA-256 checksum of every file
```

## Step 2: check

| Check | Result |
|---|---|
| Every simulated patient has a file (the script stops otherwise) | 1,123 of 1,123: 1,000 living, 123 deceased |
| Every file matches its checksum in `manifest.json` | 1,125 of 1,125 |
| No patient ID shared with `synthea-boston-v1`, `-v2` or Coherent | 0 shared |
| No record ID shared with them (the search index keys chunks by record ID) | 0 of 1,170,453 shared |
| Shared files | Only 237 hospital and clinic records, the same places as in `-v1`, with the same content apart from Synthea's usage counters |
| A second run of the first 228 patients, on another machine with another Java 17 release | 226 byte-identical; 2 got a different but equivalent blood-pressure drug |

## Step 3: compare with Boston

We compared the living patients with the city of Boston: demographics with the U.S. Census Bureau's
QuickFacts, and conditions among adults with CDC PLACES (2025 release, 2023 survey data, crude
prevalence, adults 18+). A gap is in bold when it is bigger than chance alone would explain for this
many patients: 1.96 × √(p(1 − p) / n), with p the Boston share. That is about ±3 points for 1,000
patients.

**People** (1,000 living patients)

| Group | Ours | Boston | Gap (points) |
|---|---|---|---|
| Female | 49.2% | 52.0% | −2.8 |
| Under 18 | 19.2% | 15.1% | **+4.1** |
| 65 and over | 12.0% | 13.0% | −1.0 |
| Hispanic | 24.0% | 19.3% | **+4.7** |
| White, not Hispanic | 48.2% | 44.1% | **+4.1** |
| Black | 26.3% | 20.5% | **+5.8** |
| Asian | 7.8% | 10.4% | **−2.6** |
| Two or more races | 0% | 15.3% | **−15.3** |

Most of these gaps come from Synthea's input table, not from chance: Synthea's Boston row (Suffolk County,
2015) is about 22% Hispanic, 25% Black and 19% under 18. Synthea gives every patient a single race, so nobody has
two or more.

**Conditions** (808 living adults)

| Condition | Ours | Boston | Gap (points) |
|---|---|---|---|
| High blood pressure | 21.7% | 25.6% | **−3.9** |
| Obesity | 21.2% | 23.4% | −2.2 |
| Diagnosed diabetes | 11.1% | 8.6% | **+2.5** |
| High cholesterol (adults with a cholesterol test) | 11.2% | 30.7% | **−19.5** |
| Coronary heart disease | 14.4% | 4.4% | **+10.0** |
| Chronic kidney disease (Boston: 2021) | 7.5% | 2.4% | **+5.1** |
| Cancer (excluding non-melanoma skin cancer) | 8.8% | 5.3% | **+3.5** |
| COPD | 1.4% | 4.9% | **−3.5** |
| Stroke | 0.4% | 2.6% | **−2.2** |
| Current asthma | 0.1% | 11.7% | **−11.6** |
| Depression | 0.9% | 24.0% | **−23.1** |
| Current smoking | 0.1% | 10.7% | **−10.6** |

PLACES asks adults whether a doctor ever told them they have a condition; Synthea gives coded
diagnoses. So we count:

- most conditions: a diagnosis at any time, resolved or not;
- diabetes: also complications coded "due to type 2 diabetes" (kidney, eye, nerve), since Synthea's
  export can leave out an old diabetes diagnosis while keeping its complications;
- coronary heart disease: ischemic heart disease and angina; a heart attack alone doesn't count, as
  in PLACES;
- current asthma: a diagnosis that hasn't resolved;
- obesity: the latest measured BMI of 30 or more (PLACES uses self-reported height and weight);
- smoking: the latest smoking-status record.

Common chronic conditions (blood pressure, obesity, diabetes) are within 4 points. The rest follow
Synthea's disease models, which nobody tuned to Boston. Fixing that would mean changing those modules
and recalibrating by trial runs; depression would need a new module.

Sources: U.S. Census Bureau QuickFacts, Boston city, Massachusetts (accessed Nov 8, 2026); CDC PLACES
city page for Boston, 2025 release (accessed Nov 8, 2026); chronic kidney disease from the PLACES
2023 release (2021 survey data), the last release that published it.

## Limits

- Demographics follow Suffolk County in 2015, not Boston today, and every patient has a single race.
- Disease rates are Synthea's defaults, so the question set follows the same mix: few questions
  about asthma, depression or smoking.
- Synthea exports about the last 10 years of each record. A diagnosis made earlier can be missing
  even when the condition continues: 54 adults have diabetes complications with no diabetes
  diagnosis, and 58 take a blood-pressure drug with no hypertension diagnosis (some of those drugs
  have other uses).
- Synthea's dental module adds oral-cancer codes, many of them resolved: 8.8% of adults ever had a
  cancer code, 3.3% still do.
- Exact bytes depend on the Java patch release in the generator image
  (`eclipse-temurin:17-jdk-jammy` takes the newest 17.x). Pinning the image to one release would keep
  later runs identical.
- The Boston figures are estimates: PLACES models city rates from a national survey, and both
  sources are self-reported.

## Reproduce

Get the data from DVC (tag `dataset_v4` or later):

```bash
docker compose run --rm -T dvc dvc pull data/raw/synthea-boston-1k
```

Or regenerate it with the command in Step 1 and compare your `manifest.json` with the one in DVC.
Chunks are rebuilt, not versioned:

```bash
docker compose --profile seed run --rm --no-deps ingestion python -m cli.ingest chunk \
    --fhir-dir data/raw/synthea-boston-1k/fhir --dataset synthea-boston-1k
```

`synthea-boston-1k-mini` (50 patients with small records, all in the dev split) holds byte-identical
copies of 1K files, for building pipelines; see [getting the
data](../../evaluation/datasets/synth/REFERENCE.md#getting-the-data).
