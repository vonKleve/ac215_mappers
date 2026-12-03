"""The layer rules in backend/pyproject.toml ([tool.importlinter]) hold for backend/src."""
import shutil
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]


def test_import_layers_are_respected() -> None:
    # lint-imports is installed next to the interpreter running the tests (the uv venv)
    lint_imports = shutil.which("lint-imports", path=str(Path(sys.executable).parent))
    assert lint_imports, "lint-imports not found: run `uv sync` (dev group)"
    result = subprocess.run(
        [lint_imports, "--config", str(BACKEND / "pyproject.toml"), "--no-cache", "--no-logo"],
        cwd=BACKEND, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_ingestion_job_imports_without_the_api_dependencies() -> None:
    # The ingestion image installs only the "ingestion" group, so pydantic-ai, which only the API
    # needs, must not be imported at module level on the job's path. Blocked here, because the
    # test environment has every group
    code = "import sys; sys.modules['pydantic_ai'] = None; import cli.ingest"
    result = subprocess.run([sys.executable, "-c", code], cwd=BACKEND / "src", capture_output=True, text=True,
                            check=False)
    assert result.returncode == 0, result.stderr
