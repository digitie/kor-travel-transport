"""비교할 두 리비전과 비교 실패 시 각 CI 출력의 기본값을 고정한다."""

import importlib.util
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ci/backend_ci.py"
spec = importlib.util.spec_from_file_location("backend_ci", SCRIPT)
assert spec and spec.loader
backend_ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backend_ci)


@pytest.mark.parametrize(
    ("command", "paths", "expected"),
    [
        ("changes", ["docs/readme.md"], "backend=false\ne2e=false"),
        ("changes", ["frontend/한글\t줄\n바꿈.ts"], "backend=false\ne2e=true"),
        ("changes", ["backend/app/main.py"], "backend=true\ne2e=false"),
        ("changes", [], "backend=true\ne2e=true"),
        ("changes", None, "backend=true\ne2e=true"),
    ],
)
def test_changes(
    command: str,
    paths: list[str] | None,
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    diff = Mock(return_value=paths)
    monkeypatch.setattr(backend_ci, "changed_or_none", diff)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), command, "--base", "base", "--head", "tip"])
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert backend_ci.main() == 0
    diff.assert_called_once_with("base", head="tip")
    assert output.read_text(encoding="utf-8") == expected + "\n"
