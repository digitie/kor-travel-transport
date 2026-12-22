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
    sys.exit(3)
executed = [f"{{f}}::test_{{case}}" for f in files for case in (1, 2)]
with open(os.path.join(os.environ["BACKEND_CI_RECORD_DIR"], "record.json"), "w") as handle:
    json.dump({{"executed": executed, "file_durations": {{f: 1.0 for f in files}}, "accessed": [],
               "session_seconds": 1.0}}, handle)
sys.exit(1 if "tests/test_{failing}.py" in files else 0)
"""


@pytest.fixture
def run_all(tmp_path, monkeypatch):
    def run(failing: str = "none", dead: str = "none", shards: int = 2, workers: int = 3, hold: bool = False) -> list[int]:
        fake = tmp_path / "bin" / "pytest"
        fake.parent.mkdir(exist_ok=True)
        fake.write_text(FAKE_PYTEST.format(python=sys.executable, failing=failing, dead=dead, hold=hold), encoding="utf-8")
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


def test_worker_that_dies_without_a_record_is_not_a_pass(run_all, tmp_path, monkeypatch) -> None:
    assert sorted(run_all(dead="a")) == [0, 1]
    with pytest.raises(SystemExit, match="기록을 남기지 못한"):
        _verify(tmp_path, monkeypatch, 6)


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
