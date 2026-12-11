# Synthetic patients (Synthea)

Synthetic patient records for Boston, created by [Synthea](https://synthea.mitre.org/). No real
patients, so they are safe to share and demo. `generate.sh` makes every Synthea dataset MAP uses:

| Dataset | Patients | Used for |
|---|---|---|
| `synthea-boston-v2` | 20 | The demo (5 of them) and the Tier 1 question set. The rest of this page describes it. |
| `synthea-boston-v1` | 109 | The first Boston set; `v2`'s 20 patients are its first 20 |
| `synthea-boston-1k` | 1,123 (1,000 living) | The synthetic question set and the model comparison: [how it was made and how close it is to Boston](../docs/milestone-3/synthetic-patients.md) |

## Generate and load it

From the repo root, with Docker running:

```bash
docker compose --profile seed up ingestion
```

This one-off job (the `seed` profile; a plain `docker compose up` skips it) runs two containers:

1. `synthea-generator` runs `generate.sh` and writes the dataset to `./data`.
2. `ingestion` loads 5 of the 20 patients, the demo set `synthea-boston-v2-demo` (see
   [The demo set](#the-demo-set)), into HAPI, chunks them, and embeds the chunks into pgvector.
   It exits when done. [Load all 20 patients](../docs/runbooks/local.md#load-all-20-patients) shows how to load all 20.

Safe to re-run: the generator writes the same files again, and ingestion skips patients already
in HAPI and chunks already embedded. HAPI must not hold patients loaded some other way (e.g. by
the old uploader): the loader then fails with `HAPI-2207 ... Multiple resources match`. Reset once
with `docker compose down -v` in that case.

To only generate the files without Docker (requires Java 17 or newer): `./synthea/generate.sh`.

Output (git-ignored, like all of `data/`):

```
data/raw/synthea-boston-v2/
├── fhir/
│   ├── <patient-id>.json          one FHIR file per patient (20)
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
| Population | 20 living patients | Synthea also keeps anyone who dies in the simulation (none here) |
| Seed | 42 | Same seed, same patients |
| Reference date | 2026-10-01 | Synthea's "today", used for ages |
| End date | 2026-10-01 | Simulation stops here. Without it, the data changes with the day you run it. |
| Threads | 1 | With more, Synthea occasionally records a care-plan step twice |
| Time zone | America/New_York | Synthea's dates depend on the computer's time zone (with 100 patients, UTC gave 111 patients instead of 109) |

Changing any setting creates a different dataset: bump the version in `generate.sh` (`v2` to `v3`).

`v1` (`synthea-boston-v1`) used the same settings with 100 living patients (109 in total).
Because both use seed 42, `v2`'s 20 patients are `v1`'s first 20, and their files are
byte-identical. The two shared files list a subset of `v1`'s hospitals and clinicians, differing
only in Synthea's usage counters.

## What's in it

Run `python3 synthea/profile.py` for the full summary.

- **20 patients:** 20 living, 0 deceased; 7 male, 13 female
- **Ages:** 1 child, 15 aged 18-39, 3 aged 40-64, 1 aged 65+ (median 33)
- **15,266 clinical records** (billing and audit records excluded), including 918 clinical notes
- **Lab trends (3+ readings):** cholesterol panel 6 patients, A1c 7, glucose 7, blood pressure and weight all 20
- **15,035 chunks** after `python -m cli.ingest chunk` (7,668 Observation, 2,352 Procedure,
  2,037 DiagnosticReport, 918 Encounter, 634 Condition, 579 lab/vital histories, ...)

## Test patients

Picked by fixed rules, so they are the same on every machine. Run
`python3 synthea/test_patients.py` to see each one's facts (conditions, medications, lab histories).

| Role | Patient | Patient ID | Tests whether MAP... |
|---|---|---|---|
| Trend | Rosario Ortiz, 55 M | `bff9d9d5-ee3d-d852-9c67-36d8361a4a4a` | Reports a lab history (7 LDL readings, 2018-2026) |
| Large | Jona Spinka, 76 F | `aa616abe-1761-0c9a-7959-07544679dafd` | Handles a very long record (7,112 records) |
| Child | Antonia Garibay, 16 F | `aee7bbe1-0c45-c028-1e62-1f4cdb30c273` | Says there are no cholesterol results instead of guessing |
| Sparse | Herschel Greenfelder, 32 M | `c86c400e-ff88-a1e3-2e23-caa4d8311f47` | Says when there isn't enough data (135 records) |

With only 20 patients there is no "Chronic" patient left over (the only two with a chronic
heart/metabolic diagnosis are Trend and Large) and no "Deceased" one.

### The demo set

The seed job loads 5 of the 20 patients, chosen by ID in `compose.yaml` (`--patients`), as the
dataset `synthea-boston-v2-demo`: 2,635 chunks instead of 15,035, so it loads in a fraction of
the time on any laptop.

| Patient | Chunks | Why it's in the demo |
|---|---|---|
| Rosario Ortiz | 642 | Trend: lab histories (7 LDL, 8 HbA1c readings), hypertension, hyperlipidemia |
| Corie Greenholt | 841 | Several chronic conditions; 15 HbA1c readings |
| Antonia Garibay | 304 | Child: no cholesterol results, so the answer must say none |
| Herschel Greenfelder | 138 | Sparse: the thinnest record |
| Karina Runolfsson | 710 | A lung condition: emphysema since 2007, treated with inhalers and pulmonary rehab |

Jona Spinka (Large) is left out: her record alone is 7,075 chunks, 47% of all 20 patients'.
The raw data is unchanged: the generator still writes all 20, so `dataset_v3` in DVC stays exact.

## Reproducibility check (CI)

CI's `Synthea` job runs when `synthea/` changes. It builds the generator image, generates 2 patients with
the pinned settings (dataset `synthea-ci-check`) and compares the files with
[`ci-check-manifest.json`](ci-check-manifest.json). Any drift fails the job: a new Synthea or Java
version, or a changed setting. The 2 patients (Antonia Garibay, Corie Greenholt) are byte-identical to
the same patients in `synthea-boston-v2` (`dataset_v3`). After an intended change, regenerate the
manifest with `docker compose run --rm -T synthea-generator --dataset synthea-ci-check --population 2 --seed 42`,
copy `data/raw/synthea-ci-check/manifest.json` over it, then delete `data/raw/synthea-ci-check`.

## Known quirks

- **Implausible values.** Synthea makes some mistakes. We keep them as test cases for flagging
  implausible data.
- **Patient IDs.** Synthea derives IDs from the seed, so any other dataset made with seed 42 shares
  patient IDs with this one (all 20 are in `v1`). The search index keeps each dataset's chunks
  apart (keyed by dataset and ID), so `v1` and `v2` can share a database.
- **History length.** Synthea keeps about the last 10 years of each record (its default).
- **Clean data.** No typos or missing values, and clinical notes are short and templated.

## Versioning

`manifest.json` records how the data was made and a checksum of every file.
The raw files are also versioned with DVC, from `dataset_v3` on
(see [`data-versioning/README.md`](../data-versioning/README.md)).
