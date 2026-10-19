# Synthetic test dataset (Synthea)

MAP's test dataset: synthetic patient records for Boston, created by
[Synthea](https://synthea.mitre.org/). No real patients, so it is safe to share and demo.

**Version:** `synthea-boston-v1`

## Generate it

Requires Java 17 or newer. From the repo root:

```bash
./synthea/generate.sh
```

Takes about 15 seconds. Output (git-ignored, like all of `data/`):

```
data/raw/synthea-boston-v1/
├── fhir/
│   ├── <patient-id>.json          one FHIR file per patient (109)
│   ├── hospitalInformation.json   shared: hospitals and clinics
│   └── practitionerInformation.json   shared: doctors
└── manifest.json                  settings + a checksum of every file
```

The same settings always produce byte-identical files, on any machine and any day.
To check your copy matches, compare your `manifest.json` with a teammate's.

## Settings

| Setting | Value | Why |
|---|---|---|
| Synthea version | v4.0.0 | Pinned, so everyone runs the same generator |
| Location | Boston, Massachusetts | Demographics follow census data for the city |
| Population | 100 living patients | Synthea also keeps anyone who dies in the simulation (9 here) |
| Seed | 42 | Same seed, same patients |
| Reference date | 2026-10-01 | Synthea's "today", used for ages |
| End date | 2026-10-01 | Simulation stops here. Without it, the data changes with the day you run it. |
| Threads | 1 | With more, Synthea occasionally records a care-plan step twice |
| Time zone | America/New_York | Synthea's dates depend on the computer's time zone (UTC gives 111 patients instead of 109) |

Changing any setting creates a different dataset: bump the version in `generate.sh` (`v1` to `v2`).

## Load it

With the ingestion pipeline (`python -m ingestion`):

```bash
docker compose down -v      # start from empty databases (see "Patient IDs" below)
docker compose up -d --build
docker compose exec -T app python -m ingestion all --fhir-dir data/raw/synthea-boston-v1/fhir --dataset synthea-boston-v1
```

Measured on an Apple Silicon Mac: load into HAPI 78 s, chunk 2 s, embed 972 s,
about 17.5 minutes in total. Result: 109 patients in HAPI, 91,739 chunks in pgvector.

## What's in it

Run `python3 synthea/profile.py` for the full summary.

- **109 patients:** 100 living, 9 deceased; 56 male, 53 female
- **Ages:** 21 children, 42 aged 18-39, 32 aged 40-64, 14 aged 65+ (median 34)
- **92,732 clinical records** (billing and audit records excluded), including 5,223 clinical notes
- **Lab trends (3+ readings):** cholesterol panel 50 patients, A1c 42, glucose 44, blood pressure and weight all 109

## Test patients

Picked by fixed rules, so they are the same on every machine. Run
`python3 synthea/test_patients.py` to see each one's facts (conditions, medications, lab histories).

| Role | Patient | Patient ID | Tests whether MAP... |
|---|---|---|---|
| Trend | Bryant Mosciski, 58 M | `fb0caf1f-0d9f-94d6-28fa-486bd40dd11b` | Reports a full lab history (16 LDL readings, 2017-2026) |
| Large | Chana Cruickshank, 104 F | `eea32072-e23a-f898-5717-b713dcf8859d` | Handles a very long record (11,478 records) |
| Chronic | Sharyn Hagenes, 80 F | `c053e996-a4c4-6c02-e2b6-284227156c67` | Summarizes conditions and 12 active medications |
| Child | Demarcus Jones, 14 M | `47d390c6-a1a2-1a80-dd1d-9722c7b24159` | Says there are no cholesterol results instead of guessing |
| Sparse | Donnetta Jenkins, 3-month-old F | `dd9da64b-7b38-4f91-e75d-b1268dde60d4` | Says when there isn't enough data (60 records) |
| Deceased | Lon McKenzie, died 2000 | `d57841fa-c9e2-a3d1-0e78-09bdbe4eed66` | Handles a record that ends at death |

## Known quirks

- **Implausible values.** Synthea makes some mistakes. Keep them: they are test cases for flagging
  implausible data.
  - Chana Cruickshank: hemoglobin A1c of 3.04% (normal is about 4-5.6%)
  - Donnetta Jenkins: adult blood pressure (139/88) on a 3-month-old
- **Patient IDs.** Synthea derives IDs from the seed, so any other dataset made with seed 42 shares
  some patient IDs with this one. Load one dataset into empty databases to keep them separate.
- **History length.** Synthea keeps about the last 10 years of each record (its default).
- **Clean data.** No typos or missing values, and clinical notes are short and templated.

## Versioning

`manifest.json` records how the data was made and a checksum of every file.
The dataset will also be tracked with DVC.
