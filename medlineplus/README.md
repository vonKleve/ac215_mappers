# MedlinePlus snapshot

The agent's `look_up_medlineplus` tool gives general health information from MedlinePlus.gov
(U.S. National Library of Medicine): what a condition is, what a lab test measures, what a medicine
is for. It reads `backend/src/agent/medlineplus_snapshot.json`, which this folder's scripts build
from a dated snapshot versioned with DVC (`data/medlineplus.dvc`, tag `dataset_v7`). Nothing calls
MedlinePlus while MAP runs, so answers are reproducible and there are no rate limits.

## What's in the snapshot

| In `data/medlineplus/` | What | Date |
|---|---|---|
| `mplus_topics_2026-12-01.xml` | NLM's health topic file: every topic (1,017 in English) with its "also called" names and full summary | 2026-12-01 |
| `connect-2026-12-02/` | One MedlinePlus Connect answer for each of the 1,015 codes in `data/raw/*/fhir` (conditions, labs, medicines, other observations), the code list, a report and one row per code | 2026-12-02 |

## How the tool's file is made

1. `connect_probe.py` collects the codes from the FHIR data and asks MedlinePlus Connect once per
   code, at most 80 requests a minute (Connect serves 100 a minute per IP and stops serving an IP
   for 5 minutes above that).
2. `build_snapshot.py` writes `backend/src/agent/medlineplus_snapshot.json`:
   - pages: every English health topic, plus the lab test, drug, genetics and NIH pages that Connect
     links to our codes (NIH pages without text are left out);
   - code -> pages: Connect's links; for a condition Connect misses, a topic whose name matches the
     condition's; last, the reviewed fixes in `page-overrides.csv`.

   The build report goes to `data/processed/medlineplus/build-report.md`.

1,327 pages and 852 linked codes. Share of patients whose code has a page: health conditions 97%,
labs 99%, medicines 96% (75% with a page other than a drug page).

## Refresh it

Both scripts use the standard library only. From the repo root:

```bash
curl -fL -o data/medlineplus/mplus_topics_<date>.xml https://medlineplus.gov/xml/mplus_topics_<date>.xml
uv run --no-project --python 3.14 medlineplus/connect_probe.py --out data/medlineplus/connect-<date>
uv run --no-project --python 3.14 medlineplus/build_snapshot.py \
    --topics data/medlineplus/mplus_topics_<date>.xml --connect data/medlineplus/connect-<date>
```

Pass `--out` to the probe: without it, the probe resumes the one `connect-*` folder already there.
The build reads the newest XML file and Connect folder unless given both. Review the build report's
name matches and update `page-overrides.csv`, then version it like any data: `dvc add
data/medlineplus`, `dvc push`, commit `data/medlineplus.dvc` with the rebuilt JSON, and tag the next
`dataset_vN`. For a new dataset in `data/raw` alone, rerun the probe on the existing folder with
`--recollect`: it reads the FHIR files again and asks only the codes not answered yet (each answer
keeps its own date), then rebuild.

## Terms

Health topic, lab test and genetics summaries are public domain: MAP says the information is from
MedlinePlus.gov and links each page. Drug pages are AHFS drug information, copyrighted by the
American Society of Health-System Pharmacists. No MedlinePlus logo, and no suggestion that NLM
endorses MAP.
