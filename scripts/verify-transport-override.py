#!/usr/bin/env python3
"""렌더링된 Transport Compose와 legacy 교체의 state 경계를 검증한다."""
from __future__ import annotations

import argparse
import json
import posixpath
import subprocess
import sys

EXPECTED_PORT = "12306"
EXPECTED_LOCATION = "kor-travel-transport"
CODE_SERVER = "dagster-code-server"
STATE = "/opt/dagster/state"
HEARTBEAT_FILE = "/tmp/kt-heartbeat"
HEARTBEAT_WRAPPER = [
    "python", "-m", "kortravelcommon.heartbeat", "run", "--file", HEARTBEAT_FILE,
    "--probe", "kortravelcommon.dagster_heartbeat:code_server_probe", "--",
]
HEARTBEAT_TEST = [
    "CMD", "find", HEARTBEAT_FILE, "-mmin", "+2", "-exec", "python", "-I", "-m", "kortravelcommon.heartbeat",
    "check", "--max-age", "120", "--escalate-after", "600", "--escalate-never-healthy-after", "1800",
    "--hold-while-run-workers", "--escalate-ceiling", "7200", "--file", "{}", "+",
]
STATE_VOLUME = "kor-travel-transport-dagster-state"
MANAGER_ROUTE = (
    "Use Manager v2: ktdctl service-release apply-core-candidate transport "
    "(state.seed on first attachment, volume proof only for routine deployments)."
)


def _option_is_unique(command: list[str], names: tuple[str, ...], expected: str) -> bool:
    values = [command[index + 1] for index, value in enumerate(command[:-1]) if value in names]
    return values == [expected]


def verify(document: object) -> bool:
    if not isinstance(document, dict):
        return False
    services = document.get("services")
    service = services.get(CODE_SERVER) if isinstance(services, dict) else None
    if not isinstance(service, dict):
        return False
    command = service.get("command")
    healthcheck = service.get("healthcheck")
    test = healthcheck.get("test") if isinstance(healthcheck, dict) else None
    if not isinstance(command, list) or not isinstance(test, list):
        return False
    command = [str(value) for value in command]
    test = [str(value) for value in test]
    # H1: heartbeat 래퍼(Common)가 같은 프로세스에서 code-server를 실행하고, healthcheck은 파일 신선도만 본다.
    if command[:len(HEARTBEAT_WRAPPER)] != HEARTBEAT_WRAPPER:
        return False
    command = command[len(HEARTBEAT_WRAPPER):]
    return (
        command[:3] == ["dagster", "code-server", "start"]
        and _option_is_unique(command, ("-h", "--host"), "127.0.0.1")
        and _option_is_unique(command, ("-p", "--port"), EXPECTED_PORT)
        and _option_is_unique(command, ("--location-name", "-l"), EXPECTED_LOCATION)
        and "--inject-env-vars-from-instance" in command
        and test == HEARTBEAT_TEST
    )


def _overlaps_state(path: str) -> bool:
    path = posixpath.normpath(path).rstrip("/")
    return path == STATE or path.startswith(STATE + "/") or STATE.startswith(path + "/")


def _allows_legacy_replacement(document: dict) -> bool:
    service = document["services"][CODE_SERVER]
    if any(
        _overlaps_state(mount["target"]) or mount.get("source") == STATE_VOLUME
        for mount in service.get("volumes", [])
    ) or any(_overlaps_state(path.split(":", 1)[0]) for path in service.get("tmpfs", [])):
        return False

    # Include stopped containers. An empty successful listing allows mountless rollback when
    # Compose already removed the old code server. Inspection errors must refuse replacement.
    ids = subprocess.check_output(
        [
            "docker", "container", "ls", "-aq", "--no-trunc",
            "--filter", f"label=com.docker.compose.project={EXPECTED_LOCATION}",
            "--filter", f"label=com.docker.compose.service={CODE_SERVER}",
        ],
        text=True, timeout=15, stderr=subprocess.DEVNULL,
    ).splitlines()
    if not ids:
        return True
    if len(ids) != 1:
        raise ValueError("ambiguous code server")
    mounts = json.loads(subprocess.check_output(
        ["docker", "container", "inspect", "--format", "{{json .Mounts}}", ids[0]],
        text=True, timeout=15, stderr=subprocess.DEVNULL,
    ))
    if not isinstance(mounts, list):
        raise ValueError("missing code-server mounts")
    return not any(
        _overlaps_state(mount["Destination"]) or mount.get("Name") == STATE_VOLUME
        for mount in mounts
    )


def _is_on(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "t", "yes", "y", "on"}


def _mounts(document: dict, service: dict) -> dict[str, tuple[object, object]]:
    """target마다 (type, 실제 source). 볼륨은 Compose 안의 key가 아니라 실제 이름으로 비교한다."""
    volumes = document.get("volumes") or {}
    return {
        mount["target"]: (
            mount.get("type"), (volumes.get(mount.get("source")) or {}).get("name", mount.get("source")),
        )
        for mount in service.get("volumes") or []
    }


def compare_settings(installed: dict, candidate: dict) -> tuple[list[str], list[str]]:
    """(거절할 항목, 알리기만 할 항목). 이름과 방향만 돌려주고 값은 싣지 않는다.

    거절: 서비스·mount·환경 변수가 사라지거나 빔, mount의 type·source가 바뀜, 스위치(`*_ENABLED`, `ENABLE_*`)가 켜짐에서 꺼짐으로 바뀜.
    알림: 그 밖에 달라진 환경 변수와 Compose 항목 전부(mem_limit, logging, user, tmpfs 등).
    """
    lost, changed = [], []
    for name in installed["services"].keys() | candidate["services"].keys():
        before, after = installed["services"].get(name), candidate["services"].get(name)
        if after is None:
            lost.append(name)
            continue
        if before is None:
            changed.append(name)
            continue
        old, new = before.get("environment") or {}, after.get("environment") or {}
        for key in old.keys() | new.keys():
            was, now = ("" if value is None else str(value) for value in (old.get(key), new.get(key)))
            if was == now:
                continue
            switch = (key.endswith("_ENABLED") or key.startswith("ENABLE_")) and _is_on(was) != _is_on(now)
            label = f"{name}: {key}" + (f" ({'on -> off' if _is_on(was) else 'off -> on'})" if switch else "")
            (lost if now == "" or (switch and _is_on(was)) else changed).append(label)
        old_mounts, new_mounts = _mounts(installed, before), _mounts(candidate, after)
        for target, mount in old_mounts.items():
            if target not in new_mounts:
                lost.append(f"{name}: mount {target}")
            elif new_mounts[target] != mount:
                lost.append(f"{name}: mount {target} (type or source)")
        for key in before.keys() | after.keys():
            if key != "environment" and before.get(key) != after.get(key):
                changed.append(f"{name}: {key}")
    for key in (installed.keys() | candidate.keys()) - {"services"}:
        # `x-` 앵커는 서비스에 이미 펼쳐져 위에서 비교했다.
        if not key.startswith("x-") and installed.get(key) != candidate.get(key):
            changed.append(f"top-level {key}")
    return sorted(lost), sorted(changed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--installed", help="지금 설치된 override로 렌더한 Compose JSON. 새 구성에서 사라지거나 꺼지는 설정이 있으면 거절한다",
    )
    parser.add_argument("--legacy-replacement", action="store_true")
    args = parser.parse_args()
    try:
        document = json.load(sys.stdin)
    except (json.JSONDecodeError, UnicodeDecodeError):
        print("Refusing deployment: rendered Compose is not valid JSON.", file=sys.stderr)
        return 2
    if not verify(document):
        print(
            "Refusing deployment: Dagster code-server, healthcheck, location, or gRPC port does not match Odroid (12306).",
            file=sys.stderr,
        )
        return 2
    if args.installed:
        try:
            with open(args.installed, encoding="utf-8") as stream:
                lost, changed = compare_settings(json.load(stream), document)
        except (AttributeError, KeyError, TypeError, ValueError, OSError):
            print("Refusing override replacement: could not read the installed Compose configuration.", file=sys.stderr)
            return 2
        if changed:
            print("Override replacement changes (names only): " + ", ".join(changed), file=sys.stderr)
        if lost:
            print("Refusing override replacement: settings would be lost or turned off: " + ", ".join(lost), file=sys.stderr)
            return 2
    if args.legacy_replacement:
        try:
            if _allows_legacy_replacement(document):
                return 0
        except (AttributeError, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
            print("Refusing legacy deployment: could not verify code-server state mounts.", file=sys.stderr)
        else:
            print("Refusing legacy deployment: the candidate or current code server mounts Dagster state.", file=sys.stderr)
        print(MANAGER_ROUTE, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
