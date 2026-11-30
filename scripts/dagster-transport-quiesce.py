#!/usr/bin/env python3
"""Transport Dagster location을 배포 전에 멈추고(pause·drain) 배포 뒤 원래대로 되돌린다(restore).

운영(Odroid) 호스트에서 표준 라이브러리만으로 돈다. 공용 webserver의 loopback GraphQL만 쓰고
공용 daemon·다른 테넌트의 instigator는 건드리지 않는다.

Manager `ktdctl service-release apply-core-candidate transport`는 이 상태를 **검사만** 한다
(receipt의 `instigators`와 비교해 Transport는 모두 STOPPED·나머지는 그대로, Transport active run 0,
code-server worker 0). 멈추고 되돌리는 일은 배포 담당이 이 스크립트로 한다.

    snapshot --out S   원래 상태 저장(0600, 이미 있으면 거절). S의 `instigators`가 receipt 값이다.
    pause    --snapshot S   Transport의 RUNNING schedule·sensor만 멈추고 결과를 다시 확인한다.
    drain    --snapshot S   Transport active run·worker가 0이 될 때까지 기다린다(상한 넘으면 pause 유지, 종료 3).
    check    --snapshot S   Manager와 같은 조건을 한 번 본다(0 통과, 1 미통과).
    restore  --snapshot S   저장한 상태로 되돌린다. 코드 기본값을 따르던 것은 reset으로 기본값 추종에 돌려놓는다.
    status             읽기 전용 요약.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

LOCATION = "kor-travel-transport"
DEFAULT_GRAPHQL_URL = "http://127.0.0.1:11002/graphql"
DEFAULT_CODE_SERVER = "kor-travel-transport-dagster-code-server-1"
# Manager service_release_core_candidate._ACTIVE와 같다. QUEUED·NOT_STARTED도 막는다.
ACTIVE_STATUSES = ("NOT_STARTED", "QUEUED", "STARTING", "STARTED", "CANCELING")
RUN_LIMIT = 1000
RESPONSE_LIMIT = 4 * 1024 * 1024
# Manager _WORKER_PROBE와 같다. code-server 안의 실행 중 run 프로세스 PID 목록.
WORKER_PROBE = r"""
import os,pathlib,json
rows=[]
for p in pathlib.Path('/proc').iterdir():
 if not p.name.isdigit() or int(p.name)==os.getpid():continue
 try:
  args=(p/'cmdline').read_bytes().split(b'\0')
  if b'execute_run' in args or any(a.startswith(b'from multiprocessing.spawn import spawn_main') for a in args):rows.append(int(p.name))
 except (FileNotFoundError,ProcessLookupError):pass
print(json.dumps(rows))
"""

CATALOG_QUERY = (
    "{repositoriesOrError{__typename ... on RepositoryConnection{nodes{name location{name}"
    " schedules{id name defaultStatus canReset scheduleState{status}}"
    " sensors{id name defaultStatus canReset sensorState{status}}}}}}"
)
RUNS_QUERY = (
    "{runsOrError(filter:{statuses:[" + ",".join(ACTIVE_STATUSES) + "]},limit:" + str(RUN_LIMIT) + ")"
    "{__typename ... on Runs{results{runId status repositoryOrigin{repositoryLocationName} tags{key value}}}}}"
)


class QuiesceError(RuntimeError):
    pass


class TransientError(QuiesceError):
    """webserver·docker 일시 실패. drain은 상한 안에서 다시 시도한다."""


class Dagster:
    def __init__(self, url: str, code_server: str) -> None:
        parts = urlsplit(url)
        if parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost"}:
            raise QuiesceError("공용 GraphQL은 loopback http 주소만 받는다")
        self.url = url
        self.code_server = code_server

    def graphql(self, query: str, variables: dict | None = None) -> dict:
        body = json.dumps({"query": query, "variables": variables or {}}).encode()
        request = urllib.request.Request(
            self.url, data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                raw = response.read(RESPONSE_LIMIT + 1)
        except urllib.error.HTTPError as exc:
            # Dagster는 질의 오류를 HTTP 400으로 돌려준다.
            raise QuiesceError(f"GraphQL HTTP {exc.code}: {exc.read(500).decode(errors='replace')}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise TransientError(f"GraphQL 연결 실패: {exc}") from None
        if len(raw) > RESPONSE_LIMIT:
            raise QuiesceError("GraphQL 응답 상한을 넘었다")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            raise QuiesceError("GraphQL 응답이 JSON이 아니다") from None
        if payload.get("errors") or not isinstance(payload.get("data"), dict):
            raise QuiesceError(f"GraphQL 오류: {json.dumps(payload.get('errors'), ensure_ascii=False)[:500]}")
        return payload["data"]

    def workers(self) -> list[int]:
        try:
            completed = subprocess.run(
                ["docker", "exec", self.code_server, "python", "-I", "-c", WORKER_PROBE],
                capture_output=True, text=True, timeout=60, check=False,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise TransientError(f"worker probe 실행 실패: {exc}") from None
        if completed.returncode:
            raise TransientError(f"worker probe 실패(exit {completed.returncode}): {completed.stderr.strip()[:300]}")
        try:
            rows = json.loads(completed.stdout)
        except json.JSONDecodeError:
            raise QuiesceError("worker probe 응답이 JSON이 아니다") from None
        if not isinstance(rows, list):
            raise QuiesceError("worker probe 응답이 목록이 아니다")
        return rows


def catalog(dagster: Dagster) -> list[dict]:
    """모든 location의 schedule·sensor. Manager receipt `instigators` 행 + 복원에 쓰는 필드."""
    repos = dagster.graphql(CATALOG_QUERY)["repositoriesOrError"]
    if repos.get("__typename") != "RepositoryConnection":
        raise QuiesceError("instigator catalog 조회 실패")
    if len([r for r in repos["nodes"] if r["location"]["name"] == LOCATION]) != 1:
        raise QuiesceError("Transport repository가 없거나 둘 이상이다")
    rows: list[dict] = []
    for repo in repos["nodes"]:
        for kind in ("schedule", "sensor"):
            for item in repo[kind + "s"]:
                rows.append({
                    "location": repo["location"]["name"],
                    "repository": repo["name"],
                    "kind": kind,
                    "name": item["name"],
                    "status": item[kind + "State"]["status"],
                    "id": item["id"],
                    "default_status": item["defaultStatus"],
                    "explicit": bool(item["canReset"]),
                })
    keys = [_key(r) for r in rows]
    if len(keys) != len(set(keys)) or any(r["status"] not in {"RUNNING", "STOPPED"} for r in rows):
        raise QuiesceError("instigator catalog가 올바르지 않다(중복 또는 알 수 없는 상태)")
    return rows


def _key(row: dict) -> tuple[str, str, str, str]:
    return (row["location"], row["repository"], row["kind"], row["name"])


def receipt_rows(rows: list[dict]) -> list[dict]:
    return [{k: r[k] for k in ("location", "repository", "kind", "name", "status")} for r in rows]


def statuses(rows: list[dict]) -> dict:
    return {_key(r): r["status"] for r in rows}


def expected_paused(snapshot: dict) -> dict:
    return {k: "STOPPED" if k[0] == LOCATION else v for k, v in statuses(snapshot["instigators"]).items()}


def instigator_problems(snapshot: dict, current: list[dict]) -> list[str]:
    want, have = expected_paused(snapshot), statuses(current)
    problems = []
    for key in sorted(set(want) | set(have)):
        if want.get(key) != have.get(key):
            problems.append(f"{'/'.join(key)}: 기대 {want.get(key, '없음')}, 현재 {have.get(key, '없음')}")
    return problems


def transport_runs(dagster: Dagster) -> list[dict]:
    """Transport이거나 출처가 불명확한 active run. Manager와 같이 불명확한 run도 막는다."""
    runs = dagster.graphql(RUNS_QUERY)["runsOrError"]
    if runs.get("__typename") != "Runs" or len(runs["results"]) >= RUN_LIMIT:
        raise QuiesceError("active run 관측이 불완전하다")
    blocking = []
    for row in runs["results"]:
        origin = (row.get("repositoryOrigin") or {}).get("repositoryLocationName")
        tags = [t["value"] for t in row.get("tags", []) if t["key"] == "dagster/code_location"]
        if (
            len(tags) > 1
            or not (origin or tags)
            or (origin and tags and origin != tags[0])
            or (origin or tags[0]) == LOCATION
        ):
            blocking.append({"run_id": row["runId"], "status": row.get("status"), "location": origin or (tags or [None])[0]})
    return blocking


def quiet_problems(dagster: Dagster, snapshot: dict) -> list[str]:
    problems = instigator_problems(snapshot, catalog(dagster))
    problems += [f"run {r['run_id']} {r['status']} ({r['location'] or '출처 불명'})" for r in transport_runs(dagster)]
    workers = dagster.workers()
    if workers:
        problems.append(f"code-server worker {len(workers)}개 실행 중")
    return problems


def load_snapshot(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("location") != LOCATION or not isinstance(data.get("instigators"), list) or not isinstance(data.get("transport"), list):
        raise QuiesceError(f"{path}는 이 스크립트의 snapshot이 아니다")
    return data


def write_new(path: Path, data: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def cmd_snapshot(dagster: Dagster, args) -> int:
    rows = catalog(dagster)
    transport = [r for r in rows if r["location"] == LOCATION]
    stopped = [f"{r['kind']} {r['name']}" for r in transport if r["status"] == "STOPPED"]
    if stopped and not args.allow_stopped:
        # 명시 STOPPED는 앞선 배포의 pause가 남은 것일 수 있다(restore가 영영 켜지 않는다). 저장 상태 없이 기본값 STOPPED인 것은
        # 새 release가 기본값을 RUNNING으로 바꾸면 code-server 교체 직후 돌기 시작해 Manager 사후 검사가 거절한다.
        raise QuiesceError(
            "STOPPED인 Transport instigator가 있다: " + ", ".join(stopped)
            + " — 앞선 배포의 quiesce-*.json이 있으면 그것으로 restore부터 한다. 의도한 정지라면 --allow-stopped"
        )
    data = {
        "location": LOCATION,
        "taken_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "instigators": receipt_rows(rows),
        "transport": [{k: r[k] for k in ("repository", "kind", "name", "status", "default_status", "explicit")} for r in transport],
    }
    try:
        write_new(args.out, data)
    except FileExistsError:
        raise QuiesceError(f"{args.out}가 이미 있다 — 원래 상태를 덮어쓰지 않는다") from None
    running = sum(r["status"] == "RUNNING" for r in transport)
    print(f"snapshot {args.out}: 전체 {len(rows)}개, Transport {len(transport)}개(RUNNING {running})")
    return 0


def cmd_pause(dagster: Dagster, args) -> int:
    snapshot = load_snapshot(args.snapshot)
    current = catalog(dagster)
    want, have = statuses(snapshot["instigators"]), statuses(current)
    drift = [
        "/".join(k) for k in sorted(set(want) | set(have))
        if want.get(k) != have.get(k) and not (k[0] == LOCATION and have.get(k) == "STOPPED" and k in want)
    ]
    if drift:
        raise QuiesceError("snapshot 뒤 바뀐 instigator가 있다(Manager 검사도 거절한다): " + ", ".join(drift))
    stopped = 0
    for row in current:
        if row["location"] != LOCATION or row["status"] != "RUNNING":
            continue
        if row["kind"] == "schedule":
            result = dagster.graphql(
                "mutation($id:String){stopRunningSchedule(id:$id){__typename ... on PythonError{message}}}", {"id": row["id"]}
            )["stopRunningSchedule"]
            ok = result["__typename"] == "ScheduleStateResult"
        else:
            result = dagster.graphql(
                "mutation($id:String){stopSensor(id:$id){__typename ... on PythonError{message}}}", {"id": row["id"]}
            )["stopSensor"]
            ok = result["__typename"] == "StopSensorMutationResult"
        if not ok:
            raise QuiesceError(f"{row['kind']} {row['name']} 정지 실패: {json.dumps(result, ensure_ascii=False)[:300]}")
        stopped += 1
    problems = instigator_problems(snapshot, catalog(dagster))
    if problems:
        raise QuiesceError("pause 뒤 상태가 기대와 다르다: " + "; ".join(problems))
    print(f"pause: Transport instigator {stopped}개를 멈췄다. 이제 drain으로 run·worker 종료를 기다린다.")
    return 0


def cmd_check(dagster: Dagster, args) -> int:
    problems = quiet_problems(dagster, load_snapshot(args.snapshot))
    for line in problems:
        print(line)
    print("check: 통과" if not problems else f"check: 미통과 {len(problems)}건")
    return 0 if not problems else 1


def cmd_drain(dagster: Dagster, args) -> int:
    snapshot = load_snapshot(args.snapshot)
    deadline = time.monotonic() + args.timeout
    while True:
        try:
            problems = quiet_problems(dagster, snapshot)
        except TransientError as exc:
            problems = [f"일시 실패, 다시 본다: {exc}"]
        if not problems:
            print("drain: Transport active run·worker 0, instigator는 기대대로 멈춰 있다 — 배포해도 된다.")
            return 0
        if time.monotonic() >= deadline:
            print(f"drain: {args.timeout}초 안에 비지 않았다. pause는 유지한다(restore로 되돌리거나 원인을 본다).", file=sys.stderr)
            for line in problems:
                print("  " + line, file=sys.stderr)
            return 3
        print(f"drain: 대기 {len(problems)}건 — " + "; ".join(problems[:3]), flush=True)
        time.sleep(args.interval)


def cmd_restore(dagster: Dagster, args) -> int:
    snapshot = load_snapshot(args.snapshot)
    current = {(r["kind"], r["name"]): r for r in catalog(dagster) if r["location"] == LOCATION}
    changed, missing, notes, failures = 0, [], [], []
    for saved in snapshot["transport"]:
        row = current.get((saved["kind"], saved["name"]))
        if row is None:
            missing.append(f"{saved['kind']} {saved['name']}")
            continue
        selector_kind = "scheduleSelector" if saved["kind"] == "schedule" else "sensorSelector"
        selector = {"repositoryLocationName": LOCATION, "repositoryName": row["repository"],
                    ("scheduleName" if saved["kind"] == "schedule" else "sensorName"): saved["name"]}
        if not saved["explicit"]:
            # 원래 코드 기본값을 따랐다 — 저장 상태를 지워 기본값 추종으로 돌린다(새 release 기본값 포함).
            if not row["explicit"]:
                continue
            field = "resetSchedule" if saved["kind"] == "schedule" else "resetSensor"
            if row["default_status"] != saved["status"]:
                notes.append(f"{saved['kind']} {saved['name']}: 코드 기본값이 {saved['status']}→{row['default_status']}로 바뀌어 그 값을 따른다")
        elif saved["status"] == "RUNNING":
            if row["status"] == "RUNNING" and row["explicit"]:
                continue
            field = "startSchedule" if saved["kind"] == "schedule" else "startSensor"
        else:
            if row["status"] == "STOPPED" and row["explicit"]:
                continue
            failures.append(f"{saved['kind']} {saved['name']}: 원래 명시 STOPPED인데 현재 다르다 — 손으로 확인한다")
            continue
        input_type = "ScheduleSelector" if saved["kind"] == "schedule" else "SensorSelector"
        result = dagster.graphql(
            f"mutation($s:{input_type}!){{{field}({selector_kind}:$s){{__typename ... on PythonError{{message}}}}}}",
            {"s": selector},
        )[field]
        if result["__typename"] not in {"ScheduleStateResult", "Sensor"}:
            failures.append(f"{field} {saved['name']} 실패: {json.dumps(result, ensure_ascii=False)[:300]}")
            continue
        changed += 1
    after = {(r["kind"], r["name"]): r for r in catalog(dagster) if r["location"] == LOCATION}
    wrong = []
    for saved in snapshot["transport"]:
        row = after.get((saved["kind"], saved["name"]))
        if row is None:
            continue
        want = row["default_status"] if not saved["explicit"] else saved["status"]
        if row["status"] != want or row["explicit"] != saved["explicit"]:
            wrong.append(f"{saved['kind']} {saved['name']}: 기대 {want}, 현재 {row['status']}")
    for line in notes:
        print("참고: " + line)
    if missing:
        print("새 release에 없는 instigator(건너뜀): " + ", ".join(missing))
    added = sorted(set(after) - {(s["kind"], s["name"]) for s in snapshot["transport"]})
    if added:
        print("snapshot에 없던 새 instigator(코드 기본값 그대로): " + ", ".join(f"{k} {n}" for k, n in added))
    problems = failures + [f"restore 뒤 다름: {w}" for w in wrong]
    if missing or added:
        problems.append("instigator 집합이 snapshot과 다르다 — Manager 사후 검사도 거절하는 경우다. 남은 것은 되돌렸고 차이는 손으로 정산한다")
    if problems:
        raise QuiesceError("; ".join(problems))
    print(f"restore: {changed}개를 되돌렸다. Transport instigator가 snapshot과 같다.")
    return 0


def cmd_status(dagster: Dagster, args) -> int:
    rows = [r for r in catalog(dagster) if r["location"] == LOCATION]
    for r in sorted(rows, key=lambda r: (r["kind"], r["name"])):
        print(f"{r['kind']:8} {r['status']:7} {'명시' if r['explicit'] else '기본값':3} {r['name']}")
    runs = transport_runs(dagster)
    print(f"Transport active run {len(runs)}개, worker {len(dagster.workers())}개")
    return 0


def parse(argv: list[str]):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--graphql-url", default=DEFAULT_GRAPHQL_URL)
    parser.add_argument("--code-server", default=DEFAULT_CODE_SERVER)
    sub = parser.add_subparsers(dest="command", required=True)
    snap = sub.add_parser("snapshot")
    snap.add_argument("--out", type=Path, required=True)
    snap.add_argument("--allow-stopped", action="store_true")
    for name in ("pause", "check", "restore"):
        sub.add_parser(name).add_argument("--snapshot", type=Path, required=True)
    drain = sub.add_parser("drain")
    drain.add_argument("--snapshot", type=Path, required=True)
    drain.add_argument("--timeout", type=int, default=1800)
    drain.add_argument("--interval", type=int, default=15)
    sub.add_parser("status")
    return parser.parse_args(argv)


COMMANDS = {"snapshot": cmd_snapshot, "pause": cmd_pause, "check": cmd_check,
            "drain": cmd_drain, "restore": cmd_restore, "status": cmd_status}


def main(argv: list[str] | None = None) -> int:
    args = parse(sys.argv[1:] if argv is None else argv)
    try:
        return COMMANDS[args.command](Dagster(args.graphql_url, args.code_server), args)
    except QuiesceError as exc:
        print(f"{args.command}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
