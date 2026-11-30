"""배포 전 Transport pause·drain과 배포 뒤 restore 스크립트(T-DEPLOY-02)."""

import importlib.util
import json
from pathlib import Path

import pytest

LOC = "kor-travel-transport"


def _module():
    path = Path(__file__).parents[2] / "scripts" / "dagster-transport-quiesce.py"
    if not path.exists():
        path = Path("/app/scripts/dagster-transport-quiesce.py")
    spec = importlib.util.spec_from_file_location("dagster_transport_quiesce", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


q = _module()


class FakeDagster(q.Dagster):
    """GraphQL 요청 문자열로 분기하는 메모리 공용 instance."""

    def __init__(self, items, runs=(), workers=()):
        super().__init__("http://127.0.0.1:11002/graphql", "cs")
        # items: (location, repo, kind, name) -> {"stored": None|"RUNNING"|"STOPPED", "default": ...}
        self.items = {k: dict(v) for k, v in items.items()}
        self.runs = list(runs)
        self.worker_pids = list(workers)
        self.mutations = []

    def status(self, key):
        item = self.items[key]
        return item["stored"] or item["default"]

    def graphql(self, query, variables=None):
        variables = variables or {}
        if query.startswith("{repositoriesOrError"):
            repos = {}
            for (loc, repo, kind, name), item in self.items.items():
                node = repos.setdefault((loc, repo), {"name": repo, "location": {"name": loc}, "schedules": [], "sensors": []})
                node[kind + "s"].append({
                    "id": f"{loc}|{name}", "name": name, "defaultStatus": item["default"],
                    "canReset": item["stored"] is not None, kind + "State": {"status": self.status((loc, repo, kind, name))},
                })
            return {"repositoriesOrError": {"__typename": "RepositoryConnection", "nodes": list(repos.values())}}
        if query.startswith("{runsOrError"):
            return {"runsOrError": {"__typename": "Runs", "results": self.runs}}
        for field in ("stopRunningSchedule", "stopSensor"):
            if field + "(" in query:
                key = next(k for k in self.items if f"{k[0]}|{k[3]}" == variables["id"])
                assert key[0] == LOC, "다른 테넌트를 건드렸다"
                self.items[key]["stored"] = "STOPPED"
                self.mutations.append((field, key[3]))
                return {field: {"__typename": "ScheduleStateResult" if field == "stopRunningSchedule" else "StopSensorMutationResult"}}
        for field in ("startSchedule", "startSensor", "resetSchedule", "resetSensor"):
            if field + "(" in query:
                sel = variables["s"]
                name = sel.get("scheduleName") or sel.get("sensorName")
                key = next(k for k in self.items if k[0] == sel["repositoryLocationName"] and k[3] == name)
                self.items[key]["stored"] = None if field.startswith("reset") else "RUNNING"
                self.mutations.append((field, name))
                return {field: {"__typename": "ScheduleStateResult" if "Schedule" in field else "Sensor"}}
        raise AssertionError(query)

    def workers(self):
        return list(self.worker_pids)


def _items():
    return {
        (LOC, "transport", "schedule", "airport"): {"stored": "RUNNING", "default": "STOPPED"},
        (LOC, "transport", "schedule", "fuel"): {"stored": None, "default": "RUNNING"},
        (LOC, "transport", "schedule", "manual_only"): {"stored": "STOPPED", "default": "RUNNING"},
        (LOC, "transport", "sensor", "recovery"): {"stored": "RUNNING", "default": "STOPPED"},
        ("kor-travel-weather", "weather", "schedule", "forecast"): {"stored": "RUNNING", "default": "STOPPED"},
    }


def _run(dagster, *argv):
    args = q.parse(list(argv))
    try:
        return q.COMMANDS[args.command](dagster, args)
    except q.QuiesceError as exc:
        return f"error: {exc}"


def test_full_cycle_pauses_only_transport_and_restores_original_mode(tmp_path):
    fake = FakeDagster(_items())
    snap = tmp_path / "snap.json"
    assert _run(fake, "snapshot", "--out", str(snap), "--allow-stopped") == 0
    data = json.loads(snap.read_text(encoding="utf-8"))
    assert {"location", "repository", "kind", "name", "status"} == set(data["instigators"][0])
    assert (snap.stat().st_mode & 0o777) in (0o600, 0o666)  # Windows는 권한 비트를 무시한다

    assert _run(fake, "pause", "--snapshot", str(snap)) == 0
    assert all(fake.status(k) == "STOPPED" for k in fake.items if k[0] == LOC)
    assert fake.status(("kor-travel-weather", "weather", "schedule", "forecast")) == "RUNNING"
    assert {name for _, name in fake.mutations} == {"airport", "fuel", "recovery"}
    assert _run(fake, "check", "--snapshot", str(snap)) == 0

    fake.mutations.clear()
    assert _run(fake, "restore", "--snapshot", str(snap)) == 0
    # 기본값을 따르던 fuel은 reset으로 기본값 추종에 돌아가고, 명시 RUNNING은 start, 명시 STOPPED는 그대로.
    assert sorted(fake.mutations) == [("resetSchedule", "fuel"), ("startSchedule", "airport"), ("startSensor", "recovery")]
    assert fake.items[(LOC, "transport", "schedule", "fuel")]["stored"] is None
    assert fake.status((LOC, "transport", "schedule", "manual_only")) == "STOPPED"
    # 다시 restore해도 바꿀 것이 없다.
    fake.mutations.clear()
    assert _run(fake, "restore", "--snapshot", str(snap)) == 0
    assert fake.mutations == []


def test_snapshot_never_overwrites_and_refuses_already_paused_state(tmp_path):
    fake = FakeDagster(_items())
    snap = tmp_path / "snap.json"
    assert _run(fake, "snapshot", "--out", str(snap), "--allow-stopped") == 0
    original = snap.read_text(encoding="utf-8")
    assert "이미 있다" in _run(fake, "snapshot", "--out", str(snap), "--allow-stopped")
    assert snap.read_text(encoding="utf-8") == original

    _run(fake, "pause", "--snapshot", str(snap))
    assert "STOPPED인 Transport" in _run(fake, "snapshot", "--out", str(tmp_path / "late.json"))
    assert not (tmp_path / "late.json").exists()


def test_pause_refuses_when_another_tenant_changed_since_snapshot(tmp_path):
    fake = FakeDagster(_items())
    snap = tmp_path / "snap.json"
    _run(fake, "snapshot", "--out", str(snap), "--allow-stopped")
    fake.items[("kor-travel-weather", "weather", "schedule", "forecast")]["stored"] = "STOPPED"
    assert "바뀐 instigator" in _run(fake, "pause", "--snapshot", str(snap))
    assert fake.mutations == []


def test_pause_is_rerunnable_after_partial_pause(tmp_path):
    fake = FakeDagster(_items())
    snap = tmp_path / "snap.json"
    _run(fake, "snapshot", "--out", str(snap), "--allow-stopped")
    fake.items[(LOC, "transport", "schedule", "airport")]["stored"] = "STOPPED"
    assert _run(fake, "pause", "--snapshot", str(snap)) == 0
    assert ("stopRunningSchedule", "airport") not in fake.mutations


@pytest.mark.parametrize(
    ("run", "blocks"),
    [
        ({"runId": "a", "status": "QUEUED", "repositoryOrigin": {"repositoryLocationName": LOC}, "tags": []}, True),
        ({"runId": "b", "status": "STARTED", "repositoryOrigin": None, "tags": [{"key": "dagster/code_location", "value": LOC}]}, True),
        ({"runId": "c", "status": "STARTED", "repositoryOrigin": None, "tags": []}, True),  # 출처 불명
        ({"runId": "d", "status": "STARTED", "repositoryOrigin": {"repositoryLocationName": "kor-travel-weather"}, "tags": []}, False),
    ],
)
def test_drain_blocks_on_transport_or_unclear_runs_and_keeps_pause_on_timeout(tmp_path, run, blocks):
    fake = FakeDagster(_items(), runs=[run])
    snap = tmp_path / "snap.json"
    _run(fake, "snapshot", "--out", str(snap), "--allow-stopped")
    _run(fake, "pause", "--snapshot", str(snap))
    code = _run(fake, "drain", "--snapshot", str(snap), "--timeout", "0", "--interval", "0")
    assert code == (3 if blocks else 0)
    assert all(fake.status(k) == "STOPPED" for k in fake.items if k[0] == LOC)


def test_drain_waits_for_code_server_workers(tmp_path):
    fake = FakeDagster(_items(), workers=[101])
    snap = tmp_path / "snap.json"
    _run(fake, "snapshot", "--out", str(snap), "--allow-stopped")
    _run(fake, "pause", "--snapshot", str(snap))
    assert _run(fake, "check", "--snapshot", str(snap)) == 1
    fake.worker_pids = []
    assert _run(fake, "drain", "--snapshot", str(snap), "--timeout", "0") == 0


def test_snapshot_refuses_any_stopped_transport_instigator_without_flag(tmp_path):
    # 명시 STOPPED(manual_only)는 앞선 배포의 pause 잔재일 수 있다.
    fake = FakeDagster(_items())
    assert "manual_only" in _run(fake, "snapshot", "--out", str(tmp_path / "s.json"))
    assert not (tmp_path / "s.json").exists()


def test_restore_continues_past_a_failed_mutation_and_exits_nonzero(tmp_path):
    fake = FakeDagster(_items())
    snap = tmp_path / "snap.json"
    _run(fake, "snapshot", "--out", str(snap), "--allow-stopped")
    _run(fake, "pause", "--snapshot", str(snap))
    original = fake.graphql

    def flaky(query, variables=None):
        if "startSchedule(" in query and variables["s"]["scheduleName"] == "airport":
            return {"startSchedule": {"__typename": "PythonError", "message": "boom"}}
        return original(query, variables)

    fake.graphql = flaky
    result = _run(fake, "restore", "--snapshot", str(snap))
    assert "startSchedule airport" in result
    # 실패한 것 뒤의 instigator도 되돌렸다.
    assert fake.status((LOC, "transport", "sensor", "recovery")) == "RUNNING"
    assert fake.items[(LOC, "transport", "schedule", "fuel")]["stored"] is None


def test_drain_retries_transient_failures_within_timeout(tmp_path):
    fake = FakeDagster(_items())
    snap = tmp_path / "snap.json"
    _run(fake, "snapshot", "--out", str(snap), "--allow-stopped")
    _run(fake, "pause", "--snapshot", str(snap))
    calls = {"n": 0}

    def workers():
        calls["n"] += 1
        if calls["n"] == 1:
            raise q.TransientError("docker exec timeout")
        return []

    fake.workers = workers
    assert _run(fake, "drain", "--snapshot", str(snap), "--timeout", "5", "--interval", "0") == 0
    assert calls["n"] == 2


def test_queries_validate_against_the_pinned_dagster_graphql_schema():
    graphql = pytest.importorskip("graphql")
    schema_module = pytest.importorskip("dagster_graphql.schema")
    schema = schema_module.create_schema().graphql_schema
    documents = [q.CATALOG_QUERY, q.RUNS_QUERY,
                 "mutation($id:String){stopRunningSchedule(id:$id){__typename ... on PythonError{message}}}",
                 "mutation($id:String){stopSensor(id:$id){__typename ... on PythonError{message}}}"]
    for field, selector_kind, input_type in (
        ("startSchedule", "scheduleSelector", "ScheduleSelector"), ("resetSchedule", "scheduleSelector", "ScheduleSelector"),
        ("startSensor", "sensorSelector", "SensorSelector"), ("resetSensor", "sensorSelector", "SensorSelector"),
    ):
        documents.append(f"mutation($s:{input_type}!){{{field}({selector_kind}:$s){{__typename ... on PythonError{{message}}}}}}")
    for document in documents:
        assert graphql.validate(schema, graphql.parse(document)) == [], document


def test_restore_reports_removed_and_new_instigators(tmp_path, capsys):
    fake = FakeDagster(_items())
    snap = tmp_path / "snap.json"
    _run(fake, "snapshot", "--out", str(snap), "--allow-stopped")
    _run(fake, "pause", "--snapshot", str(snap))
    del fake.items[(LOC, "transport", "sensor", "recovery")]
    fake.items[(LOC, "transport", "schedule", "brand_new")] = {"stored": None, "default": "RUNNING"}
    assert "집합이 snapshot과 다르다" in _run(fake, "restore", "--snapshot", str(snap))
    out = capsys.readouterr().out
    assert "sensor recovery" in out and "schedule brand_new" in out
    assert fake.items[(LOC, "transport", "schedule", "brand_new")]["stored"] is None


def test_only_loopback_graphql_is_accepted():
    with pytest.raises(q.QuiesceError):
        q.Dagster("http://192.168.1.13:11002/graphql", "cs")
    with pytest.raises(q.QuiesceError):
        q.Dagster("https://127.0.0.1:11002/graphql", "cs")
