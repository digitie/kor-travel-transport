"""scripts/ci/backend_ci.py — 나눠 돌린 시험의 합이 전체와 같고, 실패가 숨지 않는지."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import stat
import sys
import threading
import time
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "backend_ci.py"
_SPEC = importlib.util.spec_from_file_location("backend_ci", _PATH)
backend_ci = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(backend_ci)

IDS = [f"tests/test_{name}.py::test_{case}" for name in "abcdefgh" for case in (1, 2)]
COLLECTED = "\n".join(IDS) + f"\n\n{len(IDS)} tests collected in 0.10s\n"

# 실제 pytest 대신 받은 파일과 데이터베이스를 record.json에 적는 대역이다.
FAKE_PYTEST = """#!{python}
import json, os, subprocess, sys
files = [arg for arg in sys.argv[1:] if arg.startswith("tests/")]
print("db", os.environ["TEST_DATABASE_URL"], os.environ["DATABASE_URL"])
print([arg for arg in sys.argv if arg.startswith("--basetemp=")])
print("options", "faulthandler_timeout=300" in sys.argv)
if {hold}:
    subprocess.Popen([sys.executable, "-c", "import time; time.sleep(8)"])
if "tests/test_{dead}.py" in files:
    os.kill(os.getpid(), 9)
executed = [f"{{f}}::test_{{case}}" for f in files for case in (1, 2)]
with open(os.path.join(os.environ["BACKEND_CI_RECORD_DIR"], "record.json"), "w") as handle:
    json.dump({{"executed": executed, "file_durations": {{f: 1.0 for f in files}}, "accessed": [],
               "session_seconds": 1.0}}, handle)
sys.exit({code} if "tests/test_{failing}.py" in files else 0)
"""


@pytest.fixture
def run_all(tmp_path, monkeypatch):
    def run(failing: str = "none", dead: str = "none", shards: int = 2, workers: int = 3, hold: bool = False,
            code: int = 1) -> list[int]:
        fake = tmp_path / "bin" / "pytest"
        fake.parent.mkdir(exist_ok=True)
        fake.write_text(FAKE_PYTEST.format(python=sys.executable, failing=failing, dead=dead, hold=hold, code=code), encoding="utf-8")
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+asyncpg://u:p@localhost:5432/ktt_test")
        (tmp_path / "collected.txt").write_text(COLLECTED, encoding="utf-8")
        (tmp_path / "durations.json").write_text(json.dumps({"tests/test_a.py": 50.0}), encoding="utf-8")
        codes = []
        for shard in range(1, shards + 1):
            monkeypatch.setattr(sys, "argv", [
                "backend_ci.py", "run", "--collected", str(tmp_path / "collected.txt"),
                "--durations", str(tmp_path / "durations.json"), "--shards", str(shards), "--shard", str(shard),
                "--workers", str(workers), "--records", str(tmp_path / "records" / f"backend-shard-{shard}")])
            codes.append(backend_ci.main())
        return codes
    return run


def _verify(tmp_path, monkeypatch, shards: int) -> int:
    monkeypatch.setattr(sys, "argv", ["backend_ci.py", "verify", "--records", str(tmp_path / "records"),
                                      "--shards", str(shards)])
    return backend_ci.main()


def test_every_test_runs_once_with_its_own_database(run_all, tmp_path, monkeypatch, capfd) -> None:
    assert run_all() == [0, 0]
    output = capfd.readouterr().out
    for worker in (1, 2, 3):
        url = f"postgresql+asyncpg://u:p@localhost:5432/ktt_test_w{worker}"
        assert output.count(f"[{worker}] db {url} {url}\n") == 2
        assert output.count(f"pytest-worker-{worker}']") == 2
    assert output.count("options True") == 6
    assert _verify(tmp_path, monkeypatch, 6) == 0
    # 집계 job이 아는 조각 수와 다르면 통과하지 않는다.
    with pytest.raises(SystemExit, match="6개"):
        _verify(tmp_path, monkeypatch, 4)


@pytest.mark.parametrize("name", list("abcdefgh"))
def test_one_failing_worker_fails_its_runner(run_all, tmp_path, name, capfd) -> None:
    assert sorted(run_all(failing=name)) == [0, 1]
    # 실패한 worker만, 그 worker가 맡은 파일 목록으로 다시 돌리는 명령을 낸다.
    (path,) = re.findall(r"uv run pytest -q \$\(cat (\S+)\)", capfd.readouterr().out)
    assert Path(path).is_relative_to(tmp_path / "records")
    assert f"tests/test_{name}.py" in Path(path).read_text(encoding="utf-8").splitlines()


def test_reused_records_folder_stops_before_any_test(run_all, capfd) -> None:
    assert run_all() == [0, 0]
    capfd.readouterr()
    with pytest.raises(SystemExit, match="전에 돌린 기록"):
        run_all()
    assert "[1]" not in capfd.readouterr().out


def test_a_leftover_child_does_not_hang_the_runner(run_all, monkeypatch, capfd) -> None:
    join = threading.Thread.join
    monkeypatch.setattr(threading.Thread, "join",
                        lambda self, timeout=None: join(self, timeout and min(timeout, 0.2)))
    started = time.monotonic()
    assert run_all(shards=1, hold=True) == [0]
    assert time.monotonic() - started < 7
    assert capfd.readouterr().out.count("::warning::worker") == 3


@pytest.mark.parametrize("code", [2, 3, 4, 5])
def test_every_nonzero_exit_code_fails_even_with_a_record(run_all, code) -> None:
    """5는 pytest가 시험을 하나도 고르지 못했을 때의 코드다."""
    assert sorted(run_all(failing="a", code=code)) == [0, 1]


def test_worker_killed_by_a_signal_is_not_a_pass(run_all, tmp_path, monkeypatch, capfd) -> None:
    assert sorted(run_all(dead="a")) == [0, 1]
    assert "pytest 종료 코드 -9" in capfd.readouterr().out
    with pytest.raises(SystemExit, match="기록을 남기지 못한"):
        _verify(tmp_path, monkeypatch, 6)


def _edit_record(tmp_path: Path, edit) -> None:
    path = tmp_path / "records" / "backend-shard-1" / "worker-1" / "record.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    edit(record)
    path.write_text(json.dumps(record), encoding="utf-8")


@pytest.mark.parametrize(("edit", "message"), [
    (lambda record: record["executed"].pop(), "어느 shard도 실행하지 않은 시험 1개"),
    (lambda record: record["executed"].append(record["executed"][0]), "두 shard 이상에서 실행된 시험 1개"),
    (lambda record: record["executed"].append("tests/test_new.py::test_x"), "전체 수집에 없는 시험 1개"),
    (lambda record: record["accessed"].append("docs/new-contract.md"), "docs/new-contract.md"),
])
def test_verify_rejects_a_wrong_union(run_all, tmp_path, monkeypatch, capfd, edit, message) -> None:
    assert run_all() == [0, 0]
    _edit_record(tmp_path, edit)
    capfd.readouterr()
    assert _verify(tmp_path, monkeypatch, 6) == 1
    errors = [line for line in capfd.readouterr().out.splitlines() if line.startswith("::error::")]
    assert len(errors) == 1 and message in errors[0]


def test_verify_rejects_pieces_that_collected_different_tests(run_all, tmp_path, monkeypatch, capfd) -> None:
    assert run_all() == [0, 0]
    # 개수는 같고 이름만 다르다.
    path = tmp_path / "records" / "backend-shard-2" / "worker-1" / "collected.txt"
    path.write_text(COLLECTED.replace("test_a.py::test_1", "test_a.py::test_9"), encoding="utf-8")
    assert _verify(tmp_path, monkeypatch, 6) == 1
    assert "전체 수집 목록이 다르다" in capfd.readouterr().out


def test_worker_database_url_keeps_the_query() -> None:
    assert backend_ci.worker_database_url("postgresql://u@h/db?ssl=off", 2) == "postgresql://u@h/db_w2?ssl=off"
    for url in ("postgresql://u@h", "postgresql://u@h/"):
        with pytest.raises(SystemExit):
            backend_ci.worker_database_url(url, 1)


def test_workflow_verifies_exactly_the_pieces_it_runs() -> None:
    workflow = (_PATH.parents[2] / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    runners, workers = (int(workflow.split(f'{key}: "', 1)[1].split('"', 1)[0]) for key in ("SHARD_COUNT", "WORKERS"))
    assert f"shard: {list(range(1, runners + 1))}\n" in workflow
    assert f"verify --records .backend-ci-records --shards {runners * workers}\n" in workflow


def test_workflow_limits_changed_paths_to_default_branch_pull_requests() -> None:
    workflow = (_PATH.parents[2] / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    step = workflow.split("      - id: classify\n", 1)[1].split("\n  backend-tests:", 1)[0]
    assert "BASE_REF: ${{ github.base_ref }}" in step
    assert "DEFAULT_BRANCH: ${{ github.event.repository.default_branch }}" in step
    assert 'if [ "$EVENT_NAME" = "pull_request" ] && [ -n "$BASE_REF" ] && [ "$BASE_REF" = "$DEFAULT_BRANCH" ] &&' in step
    assert "changes --base HEAD^1 --head HEAD" in step
    assert r"printf 'backend=true\ne2e=true\n'" in step
