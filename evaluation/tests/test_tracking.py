"""W&B logging with a fake wandb module: what a run records, and the CLI flags around it."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from map_evaluation import cli, tracking
from map_evaluation.client import SearchedChunk, SearchMetadata, SearchResponse
from map_evaluation.models import EvalQuestion, QuestionResult, QuestionScores, RetrievalGold


def scores(recall: float) -> QuestionScores:
    return QuestionScores(k=8, recall=recall, precision=0.25, mrr=0.5, average_precision=0.5,
                          hit=1.0, best_possible_recall=1.0)


def result(qid: str = "q1") -> QuestionResult:
    return QuestionResult(qid=qid, question_type="trend", split="dev", found=scores(1.0), delivered=scores(0.5),
                          found_chunk_ids=["a", "b"], delivered_chunk_ids=["b"], out_of_scope_chunks=0,
                          search_seconds=0.05)


class FakeArtifact:
    def __init__(self, name: str, type: str, metadata: dict[str, object] | None = None) -> None:
        self.name, self.type, self.metadata, self.files = name, type, metadata or {}, []

    def add_file(self, path: str) -> None:
        self.files.append(path)


class FakeRun:
    def __init__(self) -> None:
        self.id, self.url = "abc123", "https://wandb.ai/team/map-eval/runs/abc123"
        self.summary: dict[str, float] = {}
        self.logged: list[dict[str, object]] = []
        self.used: list[FakeArtifact] = []
        self.outputs: list[FakeArtifact] = []
        self.finished = False

    def use_artifact(self, artifact: FakeArtifact) -> None:
        self.used.append(artifact)

    def log(self, data: dict[str, object]) -> None:
        self.logged.append(data)

    def log_artifact(self, artifact: FakeArtifact) -> None:
        self.outputs.append(artifact)

    def finish(self) -> None:
        self.finished = True


class FakeWandb:
    def __init__(self) -> None:
        self.run = FakeRun()
        self.init_kwargs: dict[str, object] = {}
        self.Artifact = FakeArtifact
        self.Table = lambda columns, data: SimpleNamespace(columns=columns, data=data)

    def init(self, **kwargs: object) -> FakeRun:
        self.init_kwargs = kwargs
        return self.run


def test_flat_summary_names_each_metric_by_group() -> None:
    assert tracking.flat_summary({"all": {"found.recall": 0.5, "n": 2}, "trend": {"found.recall": 1.0}}) == {
        "all/found.recall": 0.5, "all/n": 2, "trend/found.recall": 1.0}


def test_table_has_one_row_per_question_in_column_order() -> None:
    rows = tracking.table_rows([result("q1"), result("q2")])

    assert [row[0] for row in rows] == ["q1", "q2"]
    assert dict(zip(tracking.TABLE_COLUMNS, rows[0])) == {
        "qid": "q1", "question_type": "trend", "split": "dev", "found_recall": 1.0, "delivered_recall": 0.5,
        "best_possible_recall": 1.0, "found_precision": 0.25, "found_mrr": 0.5, "found_average_precision": 0.5,
        "found_hit": 1.0, "found_chunk_ids": "a b", "delivered_chunk_ids": "b", "out_of_scope_chunks": 0,
        "search_seconds": 0.05}


def test_config_adds_the_question_file_hash_split_and_commit(tmp_path: Path) -> None:
    path = tmp_path / "questions.v1.jsonl"
    path.write_text("{}\n", encoding="utf-8")

    config = tracking.wandb_config({"k": 8}, questions_path=path, split="dev", commit="abc1234")

    assert config == {"k": 8, "split": "dev", "question_file": "questions.v1.jsonl",
                      "question_file_sha256": tracking.file_sha256(path), "git_commit": "abc1234"}
    assert len(config["question_file_sha256"]) == 64


@pytest.mark.parametrize(("status", "expected"), [("", "abc1234"), (" M evaluation/cli.py", "abc1234+dirty")])
def test_git_commit_marks_uncommitted_changes(monkeypatch: pytest.MonkeyPatch, status: str, expected: str) -> None:
    answers = {"rev-parse": "abc1234", "status": status}
    monkeypatch.setattr(tracking, "_git", lambda *args: answers[args[0]])

    assert tracking.git_commit() == expected


def test_git_commit_is_none_outside_a_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: str) -> str:
        raise OSError("git not found")

    monkeypatch.setattr(tracking, "_git", fail)

    assert tracking.git_commit() is None


def test_artifact_name_keeps_only_allowed_characters() -> None:
    assert tracking.artifact_name(Path("smoke demo (v0).jsonl")) == "smoke-demo-v0-"
    assert tracking.artifact_name(Path("smoke-demo.v0.jsonl")) == "smoke-demo.v0"


def test_log_run_records_config_summary_table_and_both_artifacts(tmp_path: Path) -> None:
    questions, results_path = tmp_path / "q.jsonl", tmp_path / "results.json"
    questions.write_text("{}\n", encoding="utf-8")
    results_path.write_text("{}", encoding="utf-8")
    wandb = FakeWandb()

    url = tracking.log_run(wandb, project="map-eval", entity="mappers", name="tier1-dev-k8", group="k-sweep",
                           tags=["smoke"], config={"k": 8, "question_file_sha256": "h"},
                           summary={"all": {"found.recall": 0.5}}, results=[result()],
                           questions_path=questions, results_path=results_path)

    assert url == wandb.run.url and wandb.run.finished
    assert wandb.init_kwargs == {"project": "map-eval", "entity": "mappers", "name": "tier1-dev-k8",
                                 "group": "k-sweep", "tags": ["smoke"], "job_type": "tier1-eval",
                                 "config": {"k": 8, "question_file_sha256": "h"}}
    assert wandb.run.summary == {"all/found.recall": 0.5}
    assert wandb.run.logged[0]["questions"].data[0][0] == "q1"
    [dataset] = wandb.run.used
    assert (dataset.name, dataset.type, dataset.metadata, dataset.files) == ("q", "dataset", {"sha256": "h"},
                                                                             [str(questions)])
    [output] = wandb.run.outputs
    assert (output.name, output.type, output.files) == ("tier1-results-abc123", "results", [str(results_path)])


def test_offline_run_logs_the_question_file_instead_of_using_it(tmp_path: Path) -> None:
    questions = tmp_path / "q.jsonl"
    questions.write_text("{}\n", encoding="utf-8")
    wandb = FakeWandb()
    wandb.run.offline, wandb.run.url = True, None

    url = tracking.log_run(wandb, project="p", entity=None, name=None, group=None, tags=[],
                           config={"question_file_sha256": "h"}, summary={}, results=[],
                           questions_path=questions, results_path=questions)

    assert wandb.run.used == []
    assert [a.type for a in wandb.run.outputs] == ["dataset", "results"]
    assert "wandb sync" in url


def test_log_run_finishes_the_run_when_logging_fails(tmp_path: Path) -> None:
    wandb = FakeWandb()
    wandb.run.log = lambda data: (_ for _ in ()).throw(RuntimeError("network down"))
    questions = tmp_path / "q.jsonl"
    questions.write_text("{}\n", encoding="utf-8")

    with pytest.raises(RuntimeError):
        tracking.log_run(wandb, project="p", entity=None, name=None, group=None, tags=[],
                         config={"question_file_sha256": "h"}, summary={}, results=[],
                         questions_path=questions, results_path=questions)

    assert wandb.run.finished


def test_out_path_gets_a_k_suffix_only_with_several_k() -> None:
    assert cli.out_path(Path("results.json"), 8, several=False) == Path("results.json")
    assert cli.out_path(Path("out/results.json"), 12, several=True) == Path("out/results-k12.json")


def test_run_name_with_several_k_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "questions.jsonl"
    path.write_text(EvalQuestion(qid="q1", question="LDL?", question_type="trend", patient_id="p", split="dev",
                                 gold=RetrievalGold(gold_ids=frozenset(["a"]))).model_dump_json() + "\n",
                    encoding="utf-8")

    with pytest.raises(SystemExit):
        cli.main([str(path), "--k", "5", "8", "--run-name", "one-name"])


def test_cli_runs_each_k_and_writes_one_results_file_each(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "questions.jsonl"
    path.write_text(EvalQuestion(qid="q1", question="LDL?", question_type="trend", patient_id="p", split="dev",
                                 gold=RetrievalGold(gold_ids=frozenset(["a"]))).model_dump_json() + "\n",
                    encoding="utf-8")
    calls: list[int] = []

    class FakeClient:
        def __init__(self, base_url: str, *, admin_password: str, id_token: str | None = None) -> None: ...
        def login(self, patient_id: str) -> None: ...

        def search(self, question: str, patient_id: str, k: int) -> SearchResponse:
            calls.append(k)
            return SearchResponse(
                evidence=[SearchedChunk(chunk_id="a", patient_id="p", dataset_id="ds", resource_id="a")],
                delivered_chunk_ids=["a"], context_char_budget=20000,
                query_metadata=SearchMetadata(dataset_id="ds", embedding_model_id="m"))

    monkeypatch.setattr(cli, "SearchClient", FakeClient)
    monkeypatch.setenv("MAP_ADMIN_PASSWORD", "pw")

    cli.main([str(path), "--k", "5", "8", "--out", str(tmp_path / "results.json")])

    for k in (5, 8):
        written = json.loads((tmp_path / f"results-k{k}.json").read_text(encoding="utf-8"))
        assert written["config"]["k"] == k
        assert written["summary"]["all"]["found.recall"] == 1.0
    assert 5 in calls and 8 in calls
