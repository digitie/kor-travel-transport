"""Odroid 배포의 Dagster gRPC 포트 overlay 전달 계약."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

BACKEND = Path(__file__).resolve().parents[1]
# 저장소 checkout은 `<repo>/backend/tests`다. Docker 회귀 이미지는 `/app/tests`이고 무비밀 compose 계약 파일은
# `/app/compose-contract/`, scripts는 `/app/scripts`에 있다.
ROOT = BACKEND.parent if (BACKEND.parent / "transport.override.yml").is_file() else BACKEND / "compose-contract"
SCRIPTS = BACKEND / "scripts" if (BACKEND / "scripts" / "deploy-prod.sh").is_file() else BACKEND.parent / "scripts"


class _ComposeLoader(yaml.SafeLoader):
    pass


def _construct_tagged(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    return loader.construct_scalar(node)


for _tag in ("!reset", "!override"):
    _ComposeLoader.add_constructor(_tag, _construct_tagged)


def _load(path: Path) -> dict[str, Any]:
    result = yaml.load(path.read_text(encoding="utf-8"), Loader=_ComposeLoader)
    assert isinstance(result, dict)
    return result


def _flag(command: list[str], *names: str) -> str | None:
    for index, value in enumerate(command[:-1]):
        if value in names:
            return command[index + 1]
    return None


def test_tracked_odroid_override_matches_base_probe_and_uses_port_12306() -> None:
    base = _load(ROOT / "docker-compose.shared.yml")
    override = _load(ROOT / "transport.override.yml")
    base_service = base["services"]["dagster-code-server"]
    override_service = override["services"]["dagster-code-server"]
    command = override_service["command"]
    health_test = override_service["healthcheck"]["test"]

    # H1: 같은 heartbeat 래퍼·같은 파일 신선도 점검. 포트는 래퍼가 `--` 뒤 명령행에서 읽는다.
    wrapper = base_service["command"][: base_service["command"].index("--") + 1]
    assert wrapper[:3] == ["python", "-m", "kortravelcommon.heartbeat"]
    assert command[: len(wrapper)] == wrapper
    command = command[len(wrapper):]
    assert command[:3] == ["dagster", "code-server", "start"]
    assert _flag(command, "-h", "--host") == "127.0.0.1"
    assert _flag(command, "-p", "--port") == "12306"
    assert _flag(command, "--location-name", "-l") == "kor-travel-transport"
    assert health_test == base_service["healthcheck"]["test"] == [
        "CMD", "find", "/tmp/kt-heartbeat", "-mmin", "+2", "-exec", "python", "-I", "-m", "kortravelcommon.heartbeat", "check", "--max-age", "120",
    "--escalate-after", "600", "--escalate-never-healthy-after", "1800", "--hold-while-run-workers",
    "--escalate-ceiling", "7200", "--file", "{}", "+",
    ]
    assert _flag(base_service["command"], "-p", "--port") == "14005"  # n150 기본값은 유지한다.


def test_production_deployment_stages_installs_and_renders_the_override_before_build() -> None:
    stage = (SCRIPTS / "deploy-prod.sh").read_text(encoding="utf-8")
    remote = (SCRIPTS / "deploy-prod-remote.sh").read_text(encoding="utf-8")
    release_guard = (SCRIPTS / "verify-release-stage.sh").read_text(encoding="utf-8")

    assert "git ls-files --error-unmatch -- transport.override.yml" in stage
    assert "tar -tzf \"${ARCHIVE_PATH}\" | grep -x 'transport.override.yml' >/dev/null" in stage
    assert "${REMOTE_SOURCE}/transport.override.yml" in stage
    assert "transport.override.yml" in release_guard
    compose = remote[remote.index("compose() {"):remote.index("\n}\n", remote.index("compose() {"))]
    assert '-f "${TRANSPORT_OVERRIDE_FILE}"' in compose
    assert 'TRANSPORT_OVERRIDE_FILE="${TRANSPORT_OVERRIDE_DIR}/transport.override.yml"' in remote
    assert "sudo -n install -o root -g root -m 0644" in remote
    assert "sudo -n mv -fT" in remote
    preflight = remote.index('TRANSPORT_OVERRIDE_FILE="${TRANSPORT_OVERRIDE_SOURCE}" verify_legacy_compose compose')
    assert preflight < remote.index("\ninstall_transport_override\n") < remote.index("\ncompose build\n")
    assert preflight < remote.index('strict_prebuilt_gate --overlay >') < remote.index('\nif [[ "${DEPLOY_MODE}" == "prepare-shared-dagster-cutover" ]]; then')


def test_rendered_compose_guard_accepts_only_port_12306_for_command_and_healthcheck() -> None:
    verifier = SCRIPTS / "verify-transport-override.py"
    wrapper = [
        "python", "-m", "kortravelcommon.heartbeat", "run", "--file", "/tmp/kt-heartbeat",
        "--probe", "kortravelcommon.dagster_heartbeat:code_server_probe", "--",
    ]
    valid = {
        "services": {
            "dagster-code-server": {
                "command": [
                    *wrapper, "dagster", "code-server", "start", "-h", "127.0.0.1", "-p", "12306",
                    "-m", "app.dagster.definitions", "--location-name", "kor-travel-transport",
                    "--inject-env-vars-from-instance",
                ],
                "healthcheck": {"test": ["CMD", "find", "/tmp/kt-heartbeat", "-mmin", "+2", "-exec", "python", "-I", "-m", "kortravelcommon.heartbeat", "check", "--max-age", "120",
    "--escalate-after", "600", "--escalate-never-healthy-after", "1800", "--hold-while-run-workers",
    "--escalate-ceiling", "7200", "--file", "{}", "+"]},
            }
        }
    }
    accepted = subprocess.run(
        [sys.executable, str(verifier)], input=json.dumps(valid), capture_output=True, text=True, check=False
    )
    assert accepted.returncode == 0, accepted.stderr

    invalid = json.loads(json.dumps(valid))
    port_index = invalid["services"]["dagster-code-server"]["command"].index("-p") + 1
    invalid["services"]["dagster-code-server"]["command"][port_index] = "14005"
    rejected = subprocess.run(
        [sys.executable, str(verifier)], input=json.dumps(invalid), capture_output=True, text=True, check=False
    )
    assert rejected.returncode == 2
    assert "12306" in rejected.stderr

    duplicate_port = json.loads(json.dumps(valid))
    duplicate_port["services"]["dagster-code-server"]["command"][len(wrapper) + 6:len(wrapper) + 6] = [
        "--port", "14005",
    ]
    rejected_duplicate = subprocess.run(
        [sys.executable, str(verifier)], input=json.dumps(duplicate_port), capture_output=True, text=True, check=False
    )
    assert rejected_duplicate.returncode == 2


def test_odroid_overlay_adds_one_external_nocopy_state_mount_only_to_code_server() -> None:
    overlay = _load(ROOT / "transport.override.yml")
    base = _load(ROOT / "docker-compose.shared.yml")
    volume = "kor-travel-transport-dagster-state"
    assert overlay["volumes"] == {volume: {"name": volume, "external": True}}
    assert {
        name: service["volumes"] for name, service in overlay["services"].items() if "volumes" in service
    } == {
        "dagster-code-server": [
            {"type": "volume", "source": volume, "target": "/opt/dagster/state", "volume": {"nocopy": True}}
        ]
    }
    mounts = base["services"]["dagster-code-server"]["volumes"]
    assert "opinet-checkpoints:/app/collector-state" in mounts
    assert any(mount.endswith(":/app/dagster_home/dagster.yaml:ro") for mount in mounts)
    for filename in ("docker-compose.yml", "docker-compose.shared.yml", "docker-compose.transport-admin.yml"):
        assert volume not in (ROOT / filename).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("candidate_mount", "current", "allowed"),
    [
        (True, "unreachable", False),
        (False, "mounted", False),
        (False, "inspect-error", False),
        (False, "list-error", False),
        (False, "mountless", True),
        (False, "absent", True),
    ],
)
def test_legacy_guard_refuses_managed_transitions(tmp_path, candidate_mount, current, allowed):
    service = _load(ROOT / "transport.override.yml")["services"]["dagster-code-server"]
    if not candidate_mount:
        service.pop("volumes")
    docker = tmp_path / "docker"
    docker.write_text(
        """#!/bin/sh
printf '%s\\n' "$*" >> "$CALLS"
case "$2" in
  ls)
    case "$CURRENT" in
      list-error|unreachable) exit 1 ;;
      absent) exit 0 ;;
      *) echo container-id ;;
    esac ;;
  inspect)
    case "$CURRENT" in
      mounted) echo '[{"Name":"kor-travel-transport-dagster-state","Destination":"/opt/dagster/state"}]' ;;
      mountless) echo '[{"Destination":"/app/collector-state"}]' ;;
      *) exit 1 ;;
    esac ;;
  *) exit 1 ;;
esac
""",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    calls = tmp_path / "calls"
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "verify-transport-override.py"), "--legacy-replacement"],
        input=json.dumps({"services": {"dagster-code-server": service}}),
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "CURRENT": current, "CALLS": str(calls)},
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == (0 if allowed else 2), result.stderr
    if not allowed:
        assert "ktdctl service-release apply-core-candidate transport" in result.stderr
        assert "state.seed on first attachment" in result.stderr
    if candidate_mount:
        assert not calls.exists()
    else:
        observed_calls = calls.read_text().splitlines()
        assert observed_calls[0].startswith("container ls -aq")
        assert "label=com.docker.compose.project=kor-travel-transport" in observed_calls[0]
        assert "label=com.docker.compose.service=dagster-code-server" in observed_calls[0]


def test_rendered_compose_guard_rejects_an_unwrapped_code_server_or_another_probe() -> None:
    verifier = SCRIPTS / "verify-transport-override.py"
    base = _load(ROOT / "transport.override.yml")
    service = base["services"]["dagster-code-server"]
    for mutate in (
        lambda s: s.update(command=s["command"][s["command"].index("--") + 1:]),
        lambda s: s["healthcheck"].update(test=["CMD", "find", "/tmp/kt-heartbeat", "-mmin", "-2"]),
        lambda s: s["healthcheck"].update(test=["CMD-SHELL", "true"]),
    ):
        document = {"services": {"dagster-code-server": json.loads(json.dumps(service))}}
        mutate(document["services"]["dagster-code-server"])
        result = subprocess.run(
            [sys.executable, str(verifier)], input=json.dumps(document), capture_output=True, text=True, check=False
        )
        assert result.returncode == 2, document


def test_every_collection_switch_of_the_backend_also_reaches_the_code_server() -> None:
    """수집은 code-server가 한다. backend에만 선언한 스위치는 켜도 수집이 돌지 않는다(공영주차장 수집에서 있었던 일)."""
    shared = _load(ROOT / "docker-compose.shared.yml")["services"]
    backend = {
        **_load(ROOT / "docker-compose.yml")["services"]["backend"]["environment"],
        **shared["backend"]["environment"],
    }
    code_server = shared["dagster-code-server"]["environment"]
    switches = {
        key: value for key, value in backend.items()
        if key.endswith("_COLLECTION_ENABLED") or (key.startswith("ENABLE_") and key.endswith("_COLLECTION"))
    }
    assert {"ENABLE_FEE_COLLECTION", "ENABLE_INCHEON_FEE_COLLECTION", "ENABLE_INCHEON_COLLECTION"} <= switches.keys()
    assert switches["PUBLIC_PARKING_COLLECTION_ENABLED"] == "${PUBLIC_PARKING_COLLECTION_ENABLED:-false}"
    assert {key: code_server.get(key) for key in switches} == switches
    # 서버 전용 파일에 두면 저장소 파일로 바꿀 때 사라진다.
    assert "environment" not in _load(ROOT / "transport.override.yml")["services"]["dagster-code-server"]


def _rendered(environment: dict[str, str], *, state: bool = True) -> dict[str, Any]:
    service = _load(ROOT / "transport.override.yml")["services"]["dagster-code-server"]
    volumes = service["volumes"] if state else []
    return {"services": {"dagster-code-server": {**service, "volumes": volumes, "environment": environment}}}


def _compare(tmp_path: Path, installed: object, candidate: dict[str, Any]) -> tuple[int, str]:
    current = tmp_path / "installed.json"
    current.write_text(installed if isinstance(installed, str) else json.dumps(installed), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "verify-transport-override.py"), "--installed", str(current)],
        input=json.dumps(candidate), capture_output=True, text=True, check=False,
    )
    assert result.stdout == ""
    return result.returncode, result.stderr


LOST = "Refusing override replacement: settings would be lost or turned off: "
CHANGED = "Override replacement changes (names only): "


@pytest.mark.parametrize(
    ("installed", "candidate", "expected"),
    [
        ({"KEY": "SECRET-A"}, {"KEY": "SECRET-A"}, None),
        ({"KEY": ""}, {}, None),
        ({"KEY": None}, {"KEY": ""}, None),
        ({"KEY": "SECRET-A"}, {}, LOST + "dagster-code-server: KEY"),
        ({"KEY": "SECRET-A"}, {"KEY": ""}, LOST + "dagster-code-server: KEY"),
        # 스위치가 꺼지면 값이 남아 있어도 거절한다. 값이 비는 것만 보면 놓친다.
        ({"P_ENABLED": "true"}, {"P_ENABLED": "false"}, LOST + "dagster-code-server: P_ENABLED (on -> off)"),
        ({"P_ENABLED": "1"}, {"P_ENABLED": "No"}, LOST + "dagster-code-server: P_ENABLED (on -> off)"),
        ({"P_ENABLED": "True"}, {}, LOST + "dagster-code-server: P_ENABLED (on -> off)"),
        ({"ENABLE_P_COLLECTION": "true"}, {"ENABLE_P_COLLECTION": "false"}, LOST + "dagster-code-server: ENABLE_P_COLLECTION (on -> off)"),
        ({"ENABLE_P_COLLECTION": "0"}, {"ENABLE_P_COLLECTION": "1"}, CHANGED + "dagster-code-server: ENABLE_P_COLLECTION (off -> on)"),
        ({"P_ENABLED": "false"}, {"P_ENABLED": "true"}, CHANGED + "dagster-code-server: P_ENABLED (off -> on)"),
        ({}, {"P_ENABLED": "yes"}, CHANGED + "dagster-code-server: P_ENABLED (off -> on)"),
        ({"P_ENABLED": "true"}, {"P_ENABLED": "1"}, CHANGED + "dagster-code-server: P_ENABLED"),
        # 다른 값은 바꿀 수 있다. 이름은 알린다.
        ({"KEY": "SECRET-A"}, {"KEY": "SECRET-B", "NEW": "SECRET-C"}, CHANGED + "dagster-code-server: KEY, dagster-code-server: NEW"),
    ],
)
def test_replacing_the_installed_override_compares_every_environment_value(
    tmp_path, installed, candidate, expected
) -> None:
    code, stderr = _compare(tmp_path, _rendered(installed), _rendered(candidate))
    assert stderr == (f"{expected}\n" if expected else "")
    assert code == (2 if expected and expected.startswith(LOST) else 0)
    assert "SECRET" not in stderr


def test_replacing_the_installed_override_refuses_a_lost_or_repointed_mount(tmp_path) -> None:
    def document(**mount: Any) -> dict[str, Any]:
        result = _rendered({})
        result["services"]["dagster-code-server"]["volumes"][0].update(mount)
        result["volumes"] = {"kor-travel-transport-dagster-state": {"name": "state"}, "alias": {"name": "state"}}
        return result

    installed = document()
    other_name = document()
    other_name["volumes"]["kor-travel-transport-dagster-state"]["name"] = "another"
    for candidate, lost in (
        (_rendered({}, state=False), "mount /opt/dagster/state"),
        (document(type="bind"), "mount /opt/dagster/state (type or source)"),
        (document(source="another"), "mount /opt/dagster/state (type or source)"),
        (other_name, "mount /opt/dagster/state (type or source)"),
    ):
        code, stderr = _compare(tmp_path, installed, candidate)
        assert code == 2
        assert stderr.splitlines()[-1] == f"{LOST}dagster-code-server: {lost}"
    # Compose 안의 이름만 다르고 실제 볼륨이 같으면 잃는 것이 없다.
    assert _compare(tmp_path, installed, document(source="alias"))[0] == 0


def test_replacing_the_installed_override_refuses_a_lost_service_and_an_unreadable_render(tmp_path) -> None:
    installed = _rendered({})
    installed["services"]["backend"] = {"image": "SECRET"}
    assert _compare(tmp_path, installed, _rendered({})) == (2, f"{LOST}backend\n")
    assert _compare(tmp_path, _rendered({}), installed) == (0, f"{CHANGED}backend\n")
    for text in ("", "[]", "{}"):
        code, stderr = _compare(tmp_path, text, _rendered({}))
        assert code == 2 and "could not read" in stderr


def test_replacing_the_installed_override_names_every_other_setting_that_changes(tmp_path) -> None:
    settings = {
        "mem_limit": "1", "cpus": 2, "logging": {"driver": "SECRET"}, "extra_hosts": ["SECRET"], "user": "SECRET", "tmpfs": ["SECRET"],
    }
    installed = _rendered({})
    installed["services"]["dagster-code-server"].update(settings)
    installed |= {"networks": {"default": {"name": "SECRET"}}, "x-anchor": {"KEY": "SECRET"}}
    names = sorted(f"dagster-code-server: {key}" for key in settings) + ["top-level networks"]
    assert _compare(tmp_path, installed, _rendered({})) == (0, CHANGED + ", ".join(names) + "\n")


@pytest.mark.parametrize(
    ("installed", "render_fails", "replaced"),
    [("PARKING=1", False, False), ("KEPT=1", False, True), ("KEPT=1", True, False), (None, False, True)],
)
def test_deploy_script_does_not_overwrite_an_override_whose_settings_would_be_lost(
    tmp_path, installed, render_fails, replaced
) -> None:
    remote = (SCRIPTS / "deploy-prod-remote.sh").read_text(encoding="utf-8")
    start = remote.index("install_transport_override() {")
    function = remote[start:remote.index("\n}\n", start) + 3]
    source, target = tmp_path / "source.yml", tmp_path / "host" / "transport.override.yml"
    source.write_text("KEPT=1\n", encoding="utf-8")
    target.parent.mkdir()
    if installed:
        target.write_text(installed + "\n", encoding="utf-8")
    template = tmp_path / "template.json"
    template.write_text(json.dumps(_rendered({"@": "1"})), encoding="utf-8")
    # compose는 고른 override의 키 하나를 가진 렌더를 낸다. sudo는 소유자 지정만 빼고 그대로 실행한다.
    script = f"""set -euo pipefail
SCRIPT_DIR={SCRIPTS}
CANDIDATE_SHA={"c" * 40}
TRANSPORT_OVERRIDE_SOURCE={source}
TRANSPORT_OVERRIDE_DIR={target.parent}
TRANSPORT_OVERRIDE_FILE={target}
TRANSPORT_OVERRIDE_TMP=""
findmnt() {{ echo /dev/nvme0n1; }}
sudo() {{ shift; if [[ "$1" == install ]]; then cp -- "${{@: -2:1}}" "${{@: -1}}"; else "$@"; fi; }}
compose() {{
  [[ "$*" == "config --format json" ]] || return 9
  if [[ "{int(render_fails)}" == 1 && "${{TRANSPORT_OVERRIDE_FILE}}" == "{target}" ]]; then return 1; fi
  sed "s/@/$(cut -d= -f1 "${{TRANSPORT_OVERRIDE_FILE}}")/" {template}
}}
{function}
install_transport_override
"""
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    assert result.returncode == (0 if replaced else 2), result.stderr
    assert target.read_text(encoding="utf-8") == ("KEPT=1\n" if replaced else f"{installed}\n")
    assert sorted(path.name for path in target.parent.iterdir()) == [target.name]
