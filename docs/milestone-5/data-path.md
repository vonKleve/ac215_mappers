# The data path: from new data to a promoted index

Milestone 5, Eric's part. New data now reaches the live app the way new code does: through a pull
request, CI checks, an automatic deployment, and an evaluation gate. Alongside it, every part of the
data pipeline is tested in CI, and only when its files change.

| What we built | Evidence |
|---|---|
| **ML workflow:** a data pull request names a *candidate* dataset; after the merge, CD loads it next to the live one, scores it with Tier 1 and Tier 2 on the Cloud Run copy of `app`, and, when both gates pass, opens a pull request that promotes it | [The ML workflow](#the-ml-workflow), [#82](https://github.com/vonKleve/ac215_mappers/pull/82), [#83](https://github.com/vonKleve/ac215_mappers/pull/83); 13 tests (6 infra, 7 evaluation) |
| **Ingestion unit tests** on a Synthea-shaped fixture: chunker coverage 55% to 93%, indexer 29% to 100%, the ingest command line 0% to 94%; backend 81% to 89% | [Ingestion tests](#ingestion-tests), [#74](https://github.com/vonKleve/ac215_mappers/pull/74) |
| **CI runs the ingestion image itself**, which it used to build and never run | [#75](https://github.com/vonKleve/ac215_mappers/pull/75) |
| **Chunks keyed by dataset and ID**, so a candidate index can sit next to the live one in the same database | [The chunk key](#the-chunk-key), [#76](https://github.com/vonKleve/ac215_mappers/pull/76); 6 tests on a real Postgres |
| **Synthea reproducibility check:** 2 patients generated in CI match a committed manifest byte for byte; both match `dataset_v3` | [Synthea check](#synthea-reproducibility-check), [#78](https://github.com/vonKleve/ac215_mappers/pull/78) |
| **DVC check:** the pinned DVC, the team's remote, and every pointer's data in the bucket | [DVC check](#dvc-check), [#79](https://github.com/vonKleve/ac215_mappers/pull/79), [#81](https://github.com/vonKleve/ac215_mappers/pull/81) |

## The ML workflow

```mermaid
flowchart LR
  pr["Data pull request<br>dvc push, datasets.yaml:<br>candidate = new data"] --> merge[Merge to master]
  merge --> cd["CD: pulumi up<br>Cloud Run app and job<br>serve the candidate"]
  cd --> copy["Copy the folder<br>DVC bucket to bundles bucket"]
  copy --> pipe["Vertex AI pipeline<br>load the candidate,<br>Tier 1 and Tier 2, gated"]
  pipe -- both gates pass --> promote["Pull request<br>live = candidate"]
  pipe -- a gate fails --> stop["Job fails<br>live app untouched"]
  promote -- merge --> live["CD: the cluster's app<br>serves it"]
```

There is one cloud environment, so the Cloud Run copy of `app`, which the evaluation pipeline already
scored, acts as staging. [`infra/env/datasets.yaml`](../../infra/env/datasets.yaml) names two
datasets: `live`, which the cluster's `app` serves to visitors, and `candidate`, which the Cloud Run
`app` serves and the Cloud Run ingestion job loads. Both indexes are in the same Cloud SQL database,
kept apart by the dataset name ([the chunk key](#the-chunk-key)).

1. **Propose.** A pull request pushes the data with DVC, lists the dataset in `datasets.yaml` and sets
   `candidate` to it. CI's DVC check confirms the data is in the bucket (once its sign-in is set up,
   [below](#dvc-check)).
2. **Deploy.** After the merge, CD runs `pulumi up` as usual, which points the Cloud Run app and job at
   the candidate. The live app doesn't change.
3. **Evaluate.** CD's job `ml-flow` pulls the candidate's folder from DVC, copies it to the bundles
   bucket, and runs the evaluation pipeline with `--wait`: the ingestion job loads the candidate, then
   Tier 1 (search recall) and Tier 2 (cited answers, judged) score the Cloud Run app, each with its
   gate. The step fails unless the run succeeds.
4. **Promote.** If both gates pass, the job opens a pull request that sets `live` to the candidate and
   links the pipeline run. Merging it is the promotion: CD moves the cluster's `app` to the new index.
   Reverting the merge rolls back.

Design choices:

- **A person approves each promotion** by merging the pull request: the evaluation decides whether
  a candidate *may* go live, not when.
- **The pipeline's account still can't change what it loads.** The ingestion job takes its
  arguments from `datasets.yaml` through Pulumi, never from the pipeline (which can't pass
  overrides).
- **Only CD can sign in to deploy,** so the ML workflow is a job in `cd.yml`, and it runs only after a
  deploy that passed its check, and only when the deploy changed the datasets file or a data pointer.
- **A misspelled dataset name stops `pulumi up`** before anything deploys.

Tests: the committed file serves the demo set everywhere; Cloud Run gets the candidate and the
cluster the live one; promotion moves the cluster; a misspelled name fails (`infra/tests/test_datasets.py`).
The run scores the Cloud Run app, never the live URL; the ingest step runs the Cloud Run job;
patient files come from the candidate's folder; `submit` exits 1 when a gate fails the run, so
nothing is promoted (`evaluation/tests/test_pipeline.py`).

**Status.** Built and tested; it runs in the cloud from the merge into `master` on. Its first run waits
for Vertex AI to accept the Gemini calls again: since early December most are refused with "Access
requires an eligible paid billing account", which fails Tier 2, so no candidate can pass until the
project's billing account is upgraded.

## Ingestion tests

48 tests run the loader, chunker, indexer and the `cli.ingest` command line on a small folder shaped
like Synthea's output, `backend/tests/fixtures/ingestion/fhir`: 2 patients (a 3-reading HbA1c history,
a note over 2,000 characters stored twice, a PNG and a JPEG, a deceased patient, billing and audit
records) and the shared clinic and practitioner bundles. HAPI, the vector store and the embedding model
are fakes; the fake HAPI applies each transaction as the server does (placeholders become
`Type/<id>`, a reference by identifier must match exactly one record).

They check, among others: records keep their Synthea IDs and every reference ends up as `Type/<id>`;
billing records never reach HAPI; a rerun loads nothing twice; two Synthea runs that reuse an NPI can
share one server; notes are decoded, split and kept once; images are described, never embedded; an
interrupted index resumes without embedding a chunk twice; an unknown patient stops the command
before anything loads.

| File | Before | After |
|---|---|---|
| `ingestion/chunker.py` | 55% | 93% |
| `ingestion/indexer.py` | 29% | 100% |
| `cli/ingest.py` | 0% | 94% |
| `ingestion/fhir_loader.py` | 90% | 98% |
| `application/ingest.py` | 67% | 100% |
| all of `backend/src` | 81% | 89% |

CI's System job also loads its fixture patient with the ingestion image, as the cloud's ingestion
job runs it ([#75](https://github.com/vonKleve/ac215_mappers/pull/75)).

## The chunk key

The `chunks` table was keyed by record ID alone, so indexing a dataset that shares patients with
another took over the other's rows. It is now keyed by `(dataset, id)`. Setting up the tables switches
an existing table once; the app's insert names the key rather than its columns, so it works before and
after the switch, and the order of deployment doesn't matter. Deleting by ID stays within one dataset.
Six tests run the store's SQL on a real Postgres with pgvector, each in a database of its own; CI's
backend job has a Postgres service for them.

## Synthea reproducibility check

Every dataset in DVC is supposed to be regenerable. CI's `Synthea` job, which runs when `synthea/`
changes, builds the generator image, generates 2 patients with the pinned settings, and compares the
files' checksums with [`synthea/ci-check-manifest.json`](../../synthea/ci-check-manifest.json). Any
drift fails it: a new Synthea, a new Java, a changed setting. The Java base image is now pinned by
digest (Temurin 17.0.21.1_2), since its tag moves with every update.

The 2 patients are byte-identical to the same patients in `synthea-boston-v2` (`dataset_v3`):

| File | SHA-256 in CI's manifest and in `dataset_v3` |
|---|---|
| `aee7bbe1-0c45-c028-1e62-1f4cdb30c273.json` (Antonia Garibay) | `3c725051233dcbd8…128ee753` |
| `ba419d35-0dfe-8af7-347c-eebf02485a56.json` (Corie Greenholt) | `b19fbf7d2a46dbd8…e9ced259` |

The two shared files (hospitals and clinicians) differ, as [`synthea/README.md`](../../synthea/README.md)
explains for `v1` and `v2`: Synthea writes into them the providers the simulated patients used.

## DVC check

A pointer reaches GitHub with `git push` and its data the bucket with `dvc push`; forgetting the second
leaves a pointer nobody can pull. CI's `DVC` job, which runs when a pointer, `.dvc/` or
`data-versioning/` changes, checks that the image has DVC 3.67.1, that the committed `.dvc/config`
pushes to the team's bucket, and that everything each pointer names is in the bucket
([`check_pointers.py`](../../data-versioning/check_pointers.py)). It reads only the folders' listings.
Against the real bucket, on 2026-12-11:

```
ok: the default remote is map-gcs = gs://map-ac215-dvc/dvc_store
ok: data/raw.dvc: everything it names is in the bucket
ok: data/synth-qa.dvc: everything it names is in the bucket
```

In CI, the bucket part needs a read-only Google sign-in. It has a Workload Identity pool of its own,
`github-ci`, whose tokens can act only as `map-dvc-reader`, which can read the DVC bucket and nothing
else. It can't share CD's pool: `map-deployer` accepts every token of that pool that names the
repository, so a second provider there would let any pull request deploy
([#81](https://github.com/vonKleve/ac215_mappers/pull/81)). Until the sign-in is set up
([infra/README.md](../../infra/README.md#read-only-sign-in-for-cis-dvc-check)), the job checks the
config only and says so.

## Limits

- **Code and model changes aren't gated by the evaluation.** `pulumi up` updates the Cloud Run copy
  and the cluster together, so there is no point between them to evaluate. CD's HTTP check still
  checks every deploy and rolls back on failure.
- **A candidate must include the evaluation sets' patients** (the 5 demo patients), or the evaluation
  has nothing to score.
- **HAPI is shared:** a candidate's patients are loaded into the same HAPI as the live ones, though the
  live app's search never sees their chunks.
- **An evaluation keeps CD busy** until it ends (up to two hours), so later deploys wait.

## Run it yourself

```bash
# The tests
uv run pytest backend/tests evaluation/tests
cd infra && uv run pytest && cd ..
# The chunk store on a real Postgres (the Compose one)
MAP_TEST_DATABASE_URL=postgresql://postgres:mysecretpassword@localhost:5433/ehr_db \
  uv run pytest backend/tests/integration/test_chunk_store_postgres.py
# The DVC check (needs the bucket's key, see data-versioning/README.md)
docker compose run --rm -T dvc python data-versioning/check_pointers.py
# The Synthea check, as CI runs it
docker compose run --rm -T synthea-generator --dataset synthea-ci-check --population 2 --seed 42
diff -u synthea/ci-check-manifest.json data/raw/synthea-ci-check/manifest.json
rm -rf data/raw/synthea-ci-check   # or DVC counts it as new data
```

To try new data in the cloud, see [The ML flow](../../infra/README.md#the-ml-flow).
