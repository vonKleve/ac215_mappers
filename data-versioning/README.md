# Data versioning (DVC)

MAP's raw data is versioned with [DVC](https://dvc.org): Git keeps a small pointer
file (`data/raw.dvc`), and the files themselves live in a Google Cloud Storage bucket.
Each dataset version is a Git tag, so any commit says exactly which data it was built on.

## Versions

| Tag | Contents | Files | Size |
|---|---|---|---|
| `dataset_v1` | `coherent/`: Synthea Coherent Data Set (`coherent-11-07-2022`), 171 patients with FHIR + DICOM + DNA | 516 | 6.65 GB |
| `dataset_v2` | v1 + `synthea-boston-v1/`: 109 Boston patients from `synthea/generate.sh` | 628 | 6.99 GB |
| `dataset_v3` | v2 + `synthea-boston-v2/`: the 20-patient demo set (the first 20 patients of v1) | 651 | 7.04 GB |
| `dataset_v4` | v3 + `synthea-boston-1k/`: 1,000 living + 123 deceased Boston patients (`generate.sh --dataset synthea-boston-1k --population 1000 --seed 215`) | 1,777 | 10.56 GB |
| `dataset_v5` | v4 + `synthea-boston-1k-mini/` (60 patients); new pointer `data/synth-qa.dvc`: 1,943 synthetic Q&A pairs + a 120-pair mini set | 1,840 + 10 | 10.62 GB + 14 MB |
| `dataset_v6` | v5 re-split by patient: test 100 / dev 900; mini set cut to 50 dev patients (100 pairs) | 1,830 + 10 | 10.61 GB + 14 MB |
| `dataset_v7` | v6 + new pointer `data/medlineplus.dvc`: the MedlinePlus health topic file (2026-12-01) and one MedlinePlus Connect answer per code in our datasets (2026-12-02); see [medlineplus/README.md](../medlineplus/README.md) | 1,830 + 10 + 5 | 10.61 GB + 14 MB + 39 MB |
| `dataset_v8` | v7 + `data/synth-qa/eval2/`: eval set v2 (50 synthea-boston-1k patients, 147 questions, the two answer-key tables, `manifest.json`); see [evaluation/eval2/README.md](../evaluation/eval2/README.md) | 1,830 + 15 + 5 | 10.61 GB + 14 MB + 39 MB |
| `dataset_v9` | v8 + `questions-mini.jsonl`: the 24-question mini set | 1,830 + 16 + 5 | 10.61 GB + 14 MB + 39 MB |
| `dataset_v10` | v9 + `runs/2026-12-03-mini/`: the mini run's answers (both arms) and judged scores, and `compare.md` | 1,830 + 21 + 5 | 10.61 GB + 15 MB + 39 MB |

Going from v1 to v2 uploaded only the 112 new files, and v2 to v3 only 3 (see
[The demo and DVC](#the-demo-and-dvc)): unchanged or identical files are never stored twice.
The datasets themselves are described in [synthetic-patients.md](../docs/milestone-3/synthetic-patients.md)
(`synthea-boston-1k`) and [synthetic-questions.md](../docs/milestone-3/synthetic-questions.md) (`data/synth-qa`).

## Setup (once)

1. Put your GCS key at `../secrets/data-service-account.json` (next to the repo, never inside it).
2. Build the DVC container: `docker compose build dvc`

DVC runs in its own container (`data-versioning/Dockerfile`, service `dvc` in
`compose.yaml`), so nobody needs to install it. The service is in the `tools` profile:
`docker compose up` does not start it. Every command below is run from the repo root.
`-T` avoids a terminal error in Git Bash.

## Everyday use

```bash
# Get the data for the version checked out in Git (a plain pull downloads everything, ~10.6 GB; pull only the folders you need)
docker compose run --rm -T dvc dvc pull

# Only part of it, e.g. just the Synthea patients (323 MB)
docker compose run --rm -T dvc dvc pull data/raw/synthea-boston-v1

# Only the MedlinePlus snapshot (39 MB). The app doesn't need it (its file is in git): only to rebuild that file
docker compose run --rm -T dvc dvc pull data/medlineplus

# Is my data/raw exactly what the pointer says?
docker compose run --rm -T dvc dvc status

# Switch the DATA to another version (code stays as it is), and back
git checkout dataset_v1 -- data/raw.dvc
docker compose run --rm -T dvc dvc checkout
git checkout HEAD -- data/raw.dvc
docker compose run --rm -T dvc dvc checkout

# What changed between versions
docker compose run --rm -T dvc dvc diff dataset_v1 dataset_v2
```

Then load a dataset into HAPI and pgvector with the ingestion job (Postgres and HAPI running), e.g.
`docker compose --profile seed run --rm --no-deps ingestion python -m cli.ingest all --fhir-dir data/raw/synthea-boston-v1/fhir --dataset synthea-boston-v1`,
and point the app at it with `RAG_DATASET_ID` in `backend/.env.local-docker`.

## Making a new version

```bash
# 1. Change data/raw (add a dataset folder, regenerate, ...)
# 2. Snapshot it, upload it, record it in Git
docker compose run --rm -T dvc dvc add data/raw
docker compose run --rm -T dvc dvc push
git add data/raw.dvc
git commit -m "Data: dataset_vN = ..."
git tag -a dataset_vN -m "dataset_vN: ..."
git push --atomic origin <branch> dataset_vN
```

Always `dvc push` before `git push`: otherwise teammates get a pointer to files the
bucket doesn't have yet.

## The demo and DVC

The demo's raw data is `synthea-boston-v2` (the seed job loads 5 of its 20 patients). There are
two ways to get it, and both give the same bytes:

- **Regenerate it** (no key needed; this is how anyone outside the team runs the demo):
  `docker compose --profile seed up ingestion` runs `synthea/generate.sh`, then loads the result.
- **Pull it:** `docker compose run --rm -T dvc dvc pull data/raw/synthea-boston-v2`.

After the seed job regenerates the folder, `dvc status` still reports no change: that is the
check that generation is reproducible.

`synthea-boston-v2` is the first 20 patients of `synthea-boston-v1`: the same settings and seed,
with a population of 20 instead of 100. Its 20 patient files are byte-identical to their v1
copies, so DVC stores them once. Only the two shared files differ: they list a subset of v1's
hospitals and clinicians, with smaller usage counters.

## The cloud and DVC

The cloud ingestion job doesn't run DVC. It reads plain FHIR files from its own bucket (the
`data-bundles` bucket that `pulumi up` creates), mounted read-only at `data/raw`. So data reaches the
cloud in two steps: `dvc pull` the folder here, then upload it to that bucket
([cloud runbook, step 5](../docs/runbooks/cloud.md#5-load-the-data)). The DVC bucket stays the
source of truth; the bundles bucket holds a working copy of the folders the cloud uses.

## How it works

- **Fingerprints.** `dvc add` computes the MD5 of every file's contents. The folder gets
  a listing of `(path, fingerprint)` pairs, and the listing's own fingerprint goes into
  `data/raw.dvc`. Changing any byte of any file changes that pointer.
- **Three copies, one pointer.** `data/raw/` is your working copy; `.dvc/cache/` holds
  every version you have added or pulled, named by fingerprint; the bucket
  (`gs://map-ac215-dvc/dvc_store`) holds every version anyone has pushed, laid out the
  same way. Git holds only `data/raw.dvc`.
- **Deduplication.** Content is stored under its fingerprint, so identical files are
  stored once (15 of Coherent's DNA files are identical) and a new version uploads only
  new or changed files.
- **Nothing is overwritten.** A changed file gets a new fingerprint, so older versions
  stay intact in the bucket.
- **Reverting.** `dvc checkout --force` puts `data/raw` back exactly as the pointer says:
  edited files are restored and files that were never `dvc add`-ed are removed.

## Design decisions

- **Version the inputs, rebuild the rest.** Only `data/raw` is versioned. Chunks
  (`data/processed`), HAPI and pgvector are derived: the ingestion pipeline rebuilds them
  from a data version plus code, and records the dataset and embedding model in
  `chunk_datasets`.
- **Why DVC.** Our raw data is a few hundred files (JSON, DICOM, CSV) that rarely change.
  DVC versions them with nothing to run but a bucket, ties each data version to a Git
  commit, uploads only changes, and lets anyone pull an exact version or just part of it.
  Git LFS would put the data on GitHub (data stays off GitHub); lakeFS needs its own
  server; Delta Lake and Iceberg are for tables, not files.
- **Why store the generated data instead of regenerating it.** The same Synthea settings
  produced 105, 109 or 111 patients depending on the machine's locale and time zone
  (both fixed in `synthea/generate.sh`). DVC keeps the exact bytes.
- **Container, modeled on the class demo, without gcsfuse.** The demo mounts a bucket
  folder into the container; our data is on local disk, so no FUSE mount or
  `--privileged` is needed.
- **`.gitignore` uses `/data/?*/`.** With `data/`, DVC refuses to create `data/raw.dvc`;
  with `/data/*` plus an exception, DVC's own `.gitignore` reader skips `data/` and finds
  no pointer. `/data/?*/` ignores every folder under `data/` and keeps the pointer visible.
- **Squash-merge, tags pushed first.** Like every PR, data-versioning PRs are squash-merged,
  so the tagged commits are not in `master`'s history. A tag pushed to GitHub keeps its commit,
  and `git checkout dataset_v1 -- data/raw.dvc` works from any branch. Push the tag before merging.
- **The generator's scratch folder is ignored.** `synthea/generate.sh` works in
  `data/raw/.<dataset>-tmp/` and deletes it when done; `.dvcignore` keeps a leftover from a failed
  run out of every version.
- **No MIMIC-IV.** Its license and use restrictions keep it out of DVC and the team bucket.

## Tips

- Save disk space: `dvc config --local cache.type hardlink,copy` makes `data/raw` hard
  links into the cache instead of copies. The files become read-only; regenerate them
  rather than editing them in place.
- Never commit the key. `../secrets/` is outside the repo for that reason.
