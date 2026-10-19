"""The layer rules in backend/pyproject.toml ([tool.importlinter]) hold for backend/src."""
import shutil
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def test_import_layers_are_respected() -> None:
    # lint-imports is installed next to the interpreter running the tests (the uv venv)
    lint_imports = shutil.which("lint-imports", path=str(Path(sys.executable).parent))
    assert lint_imports, "lint-imports not found: run `uv sync` (dev group)"
    result = subprocess.run(
        [lint_imports, "--config", str(BACKEND / "pyproject.toml"), "--no-cache", "--no-logo"],
        cwd=BACKEND, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
