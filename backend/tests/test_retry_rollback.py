"""저장소 이력 없이 실제 통합·분리 후보를 임시 경로에서 각각 로드한다."""

import os
import shutil
import subprocess
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from dagster import Definitions
from dagster._core.storage.defs_state.base import set_defs_state_storage

ROOT = Path(__file__).resolve().parents[2]
PATCH = ROOT / "docs/runbooks/transport-retry-split.patch"
SOURCE = Path("backend/app/dagster/definitions.py")
PREFIX = "transport_infra_retry"
JOBS = {"realtime_collection_job", "rest_area_reference_collection_job", "rest_area_food_collection_job"}


# 별도 코드 서버에서 로드할 후보가 이전 시험에서 이미 폐기한 runs.db를 참조하지 않게 한다.
@set_defs_state_storage(None)
def _check_candidate(path, split, monkeypatch):
    spec = spec_from_file_location("app.dagster._retry_candidate", path)
    assert spec and spec.loader
    candidate = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, candidate)
    spec.loader.exec_module(candidate)
    Definitions.validate_loadable(candidate.definitions)
    retries = [s for s in candidate.definitions.get_repository_def().sensor_defs if s.name.startswith(PREFIX)]
    expected = {f"{PREFIX}_{job}": [job] for job in JOBS} if split else {PREFIX: sorted(JOBS)}
    assert len(retries) == len(expected)
    assert {s.name: sorted(t.job_name for t in s.targets) for s in retries} == expected
    for sensor in retries:
        assert sensor.default_status.name == "STOPPED"
        assert sensor.minimum_interval_seconds == 60
    for job in JOBS:
        assert candidate._recovery_policy(job).max_runtime_seconds == candidate.job_max_runtime_seconds(job)


def test_retry_rollback_patch(tmp_path, monkeypatch):
    # 분리 후보에서도 같은 시험을 돌릴 수 있도록 방향만 뒤집는다.
    files = [SOURCE, *(Path(f"backend/tests/test_{name}.py") for name in (
        "common_recovery_adoption", "dagster_definitions", "dagster_runtime", "job_runtime_priority",
    ))]
    for path in files:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, tmp_path / path)
    source = tmp_path / SOURCE
    split = "infrastructure_retry_sensor_for_jobs(" not in source.read_text(encoding="utf-8")
    _check_candidate(source, split, monkeypatch)
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp_path.parent)}
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(key, None)
    for reverse in (split, not split):
        command = ["git", "apply", *(["--reverse"] if reverse else [])]
        subprocess.run([*command, "--check", PATCH], cwd=tmp_path, env=env, check=True)
        subprocess.run([*command, PATCH], cwd=tmp_path, env=env, check=True)
        if reverse == split:
            _check_candidate(source, not split, monkeypatch)
    for path in files:
        assert (tmp_path / path).read_bytes() == (ROOT / path).read_bytes()
