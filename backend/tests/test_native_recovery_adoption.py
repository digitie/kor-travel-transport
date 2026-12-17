"""Common native 복구 센서는 운영 origin ID를 준 경우에만 STOPPED로 등록하고 다른 정의를 바꾸지 않는다."""
import importlib
import logging
from unittest.mock import Mock

import pytest
from dagster import DefaultSensorStatus

from app.dagster import native_recovery

_ENV = native_recovery.ORIGIN_ENV
_VALID = "0123456789abcdef" * 2 + "01234567"


@pytest.mark.parametrize("value", [None, "", " ", "\t\n"])
def test_missing_origin_registers_nothing_silently(value, monkeypatch, caplog):
    if value is None:
        monkeypatch.delenv(_ENV, raising=False)
    else:
        monkeypatch.setenv(_ENV, value)
    with caplog.at_level(logging.WARNING):
        assert native_recovery.native_recovery_sensors() == []
    assert not caplog.records


@pytest.mark.parametrize("value", [
    "not-an-origin", "a" * 39, "a" * 41, "A" * 40, "g" * 40,
    " " + _VALID, _VALID + " ", _VALID + "\n", "０" * 40, "sensitive-invalid-value",
])
def test_invalid_origin_warns_without_echoing_value(value, monkeypatch, caplog):
    monkeypatch.setenv(_ENV, value)
    with caplog.at_level(logging.WARNING):
        assert native_recovery.native_recovery_sensors() == []
    assert len(caplog.records) == 1
    assert _ENV in caplog.text
    assert value.strip() == "" or value not in caplog.text


def test_valid_origin_registers_common_sensor_stopped_with_transport_scope(monkeypatch):
    monkeypatch.setenv(_ENV, _VALID)
    factory = Mock(wraps=native_recovery.native_incarnation_recovery_sensor)
    monkeypatch.setattr(native_recovery, "native_incarnation_recovery_sensor", factory)
    sensors = native_recovery.native_recovery_sensors()
    factory.assert_called_once_with(
        name="transport_native_incarnation_recovery",
        project="transport",
        location_name="kor-travel-transport",
        repository_origin_id=_VALID,
    )
    [sensor] = sensors
    assert sensor.default_status is DefaultSensorStatus.STOPPED
    assert sensor.minimum_interval_seconds == 60


def test_scope_matches_job_tags_and_workspace():
    """센서의 소유 판정(project·code_location 태그)이 실제 job 태그·workspace 이름과 같아야 정산한다."""
    from pathlib import Path

    from app.dagster.definitions import definitions

    jobs = definitions.get_repository_def().get_all_jobs()
    assert jobs
    for job in jobs:
        tags = job.tags
        assert tags["kortravelcommon/project"] == native_recovery.PROJECT, job.name
        assert tags["kortravelcommon/job"] == f"{native_recovery.PROJECT}/{job.name}", job.name
        assert tags["dagster/code_location"] == native_recovery.LOCATION_NAME, job.name
    workspace = (Path(__file__).resolve().parents[1] / "dagster_home" / "workspace.yaml").read_text()
    assert f"location_name: {native_recovery.LOCATION_NAME}" in workspace


@pytest.mark.parametrize("value", [None, "private-invalid-origin", _VALID])
def test_optional_registration_preserves_existing_definitions(value, monkeypatch):
    from app.dagster import definitions as module

    def snapshot():
        repo = module.definitions.get_repository_def()
        return {
            "jobs": {job.name: (dict(job.tags), job.executor_def.name) for job in repo.get_all_jobs()},
            "schedules": {s.name: (s.cron_schedule, s.default_status) for s in repo.schedule_defs},
            "sensors": {s.name: s.default_status for s in repo.sensor_defs},
        }

    monkeypatch.delenv(_ENV, raising=False)
    baseline = snapshot()
    if value is None:
        monkeypatch.delenv(_ENV, raising=False)
    else:
        monkeypatch.setenv(_ENV, value)
    try:
        importlib.reload(module)
        after = snapshot()
    finally:
        monkeypatch.delenv(_ENV, raising=False)
        importlib.reload(module)
    added = set(after["sensors"]) - set(baseline["sensors"])
    assert added == ({"transport_native_incarnation_recovery"} if value == _VALID else set())
    assert {k: v for k, v in after["sensors"].items() if k not in added} == baseline["sensors"]
    assert after["jobs"] == baseline["jobs"]
    assert after["schedules"] == baseline["schedules"]
    if added:
        assert after["sensors"]["transport_native_incarnation_recovery"] is DefaultSensorStatus.STOPPED
