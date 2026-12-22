"""유가 통계 4일 복구 스크립트: 온전한 백업이 없으면 적용도 되돌리기도 DB에 닿지 않는다."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "repair-fuel-partial-days.sh"
TABLES = ("fuel_statistics_daily", "fuel_statistics_history")
pytestmark = pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="운영 호스트용 bash 스크립트")


@pytest.fixture
def run(tmp_path: Path):
    fake = tmp_path / "psql"
    fake.write_text('#!/bin/bash\nfor a in "$@"; do case "$a" in COPY*) seq 1 "$(cat rows)"; exit;; esac; done\n'
                    'echo "$*" >> calls; cat >> calls\n')
    fake.chmod(0o755)
    (tmp_path / "rows").write_text("2732")

    def execute(*args: str):
        return subprocess.run(["bash", str(SCRIPT), *args], cwd=tmp_path, capture_output=True, text=True,
                              env={**os.environ, "REPAIR_PSQL": str(fake)}, check=False)

    return execute


def _backup(run) -> Path:
    result = run("backup")
    assert result.returncode == 0, result.stderr
    return Path(result.stdout.strip().removeprefix("백업 폴더: "))


def test_rollback_restores_every_backed_up_row(run, tmp_path) -> None:
    folder = _backup(run)
    assert folder.name.startswith("fuel-partial-days-2")
    assert run("rollback", str(folder)).returncode == 0
    sent = (tmp_path / "calls").read_text()
    assert sent.count("DELETE FROM") == sent.count("RAISE EXCEPTION") == 2 and sent.rstrip().endswith("COMMIT;")
    assert sent.splitlines().count("2732") == 2


@pytest.mark.parametrize("damage", ["missing-folder", "missing-file", "empty-file", "short-file", "edited", "unfinished"])
@pytest.mark.parametrize("command", ["apply", "rollback"])
def test_nothing_reaches_the_database_without_a_whole_backup(run, tmp_path, command, damage) -> None:
    folder = _backup(run)
    target = folder / f"{TABLES[1]}.copy"
    if damage == "missing-folder":
        folder = tmp_path / "none"
    elif damage == "missing-file":
        target.unlink()
    elif damage == "empty-file":
        target.write_text("")
    elif damage == "short-file":
        target.write_text("1\n")
    elif damage == "edited":
        target.write_text(target.read_text().replace("17\n", "18\n", 1))
    else:
        (folder / "SHA256SUMS").unlink()
    result = run(command, str(folder))
    assert result.returncode == 1 and "멈춤" in result.stderr
    assert not (tmp_path / "calls").exists()


def test_backup_after_the_repair_is_refused_and_keeps_the_original(run, tmp_path) -> None:
    folder = _backup(run)
    before = {path.name: path.read_bytes() for path in folder.iterdir()}
    (tmp_path / "rows").write_text("1711")
    result = run("backup")
    assert result.returncode != 0
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before
