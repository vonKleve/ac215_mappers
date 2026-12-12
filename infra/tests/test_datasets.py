"""Which dataset each copy of app serves (datasets.py, env/datasets.yaml): the cluster's app and
ingestion job the live one, the Cloud Run copy and job, which the evaluation pipeline scores, the
candidate. Each test runs the whole Pulumi program against mocks (conftest.py)."""
import sys
from pathlib import Path

import pytest
import yaml

DEMO_PATIENTS = ["bff9d9d5-ee3d-d852-9c67-36d8361a4a4a", "ba419d35-0dfe-8af7-347c-eebf02485a56",
                 "aee7bbe1-0c45-c028-1e62-1f4cdb30c273", "c86c400e-ff88-a1e3-2e23-caa4d8311f47",
                 "35b353dd-402b-571a-d67a-af0a104d0854"]


def datasets_file(folder: Path, live: str, candidate: str) -> str:
    """A datasets file with the demo set and a regenerated v3 of it (the whole folder)."""
    path = folder / "datasets.yaml"
    path.write_text(yaml.safe_dump({"live": live, "candidate": candidate, "datasets": {
        "synthea-boston-v2-demo": {"folder": "synthea-boston-v2", "patients": DEMO_PATIENTS},
        "synthea-boston-v3": {"folder": "synthea-boston-v3"},
    }}), encoding="utf-8")
    return str(path)


def cloud_run_app_dataset(resources: dict) -> str:
    [env] = [e for e in resources["app"]["template"]["containers"][0]["envs"] if e["name"] == "RAG_DATASET_ID"]
    return env["value"]


def cloud_run_job_args(resources: dict) -> list[str]:
    return resources["ingestion"]["template"]["template"]["containers"][0]["args"]


def cronjob_args(resources: dict) -> list[str]:
    return resources["ingestion-cronjob"]["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["args"]


def test_the_committed_file_serves_the_demo_set_everywhere(deploy) -> None:
    # Nothing is being tried: both apps and both jobs serve and load the 5 demo patients
    resources = deploy()

    assert resources["app-env"]["data"]["RAG_DATASET_ID"] == cloud_run_app_dataset(resources) == "synthea-boston-v2-demo"
    assert cloud_run_job_args(resources) == cronjob_args(resources) == [
        "-m", "cli.ingest", "all", "--fhir-dir", "data/raw/synthea-boston-v2/fhir",
        "--dataset", "synthea-boston-v2-demo", "--patients", *DEMO_PATIENTS]


def test_cloud_run_serves_and_loads_the_candidate_and_the_cluster_the_live_one(deploy, tmp_path: Path) -> None:
    resources = deploy(datasetsFile=datasets_file(tmp_path, live="synthea-boston-v2-demo", candidate="synthea-boston-v3"))

    assert cloud_run_app_dataset(resources) == "synthea-boston-v3"
    assert cloud_run_job_args(resources) == ["-m", "cli.ingest", "all", "--fhir-dir", "data/raw/synthea-boston-v3/fhir",
                                             "--dataset", "synthea-boston-v3"]   # no list: the whole folder
    assert resources["app-env"]["data"]["RAG_DATASET_ID"] == "synthea-boston-v2-demo"
    assert cronjob_args(resources)[cronjob_args(resources).index("--dataset") + 1] == "synthea-boston-v2-demo"


def test_promoting_the_candidate_moves_the_cluster_to_it(deploy, tmp_path: Path) -> None:
    resources = deploy(datasetsFile=datasets_file(tmp_path, live="synthea-boston-v3", candidate="synthea-boston-v3"))

    assert resources["app-env"]["data"]["RAG_DATASET_ID"] == cloud_run_app_dataset(resources) == "synthea-boston-v3"
    assert cronjob_args(resources) == cloud_run_job_args(resources)


@pytest.mark.parametrize("role", ["live", "candidate"])
def test_a_name_missing_from_the_list_stops_the_program(deploy, tmp_path: Path, role: str) -> None:
    # datasets.py loads the file when the program imports it, so this error stops `pulumi up`
    # before anything is deployed
    deploy()
    names = {"live": "synthea-boston-v2-demo", "candidate": "synthea-boston-v2-demo"} | {role: "synthea-bostn-v3"}

    with pytest.raises(ValueError, match=f"{role} is 'synthea-bostn-v3', which is not under `datasets`"):
        sys.modules["datasets"].load(Path(datasets_file(tmp_path, **names)))


def test_the_stack_outputs_name_the_datasets(deploy, tmp_path: Path) -> None:
    deploy(datasetsFile=datasets_file(tmp_path, live="synthea-boston-v2-demo", candidate="synthea-boston-v3"))
    datasets = sys.modules["datasets"]

    assert (datasets.live.name, datasets.candidate.name, datasets.candidate.folder) == (
        "synthea-boston-v2-demo", "synthea-boston-v3", "synthea-boston-v3")
