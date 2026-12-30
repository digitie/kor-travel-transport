"""Odroid 실제 포트와 공식 배포·gateway·관리 UI의 단일 계약."""
import os
import re
import subprocess
from pathlib import Path

from test_dagster_healthcheck_contract import ROOT, _ComposeLoader
import pytest
import yaml

BACKEND = Path(__file__).resolve().parents[1]
SCRIPTS = BACKEND / "scripts" if (BACKEND / "scripts").is_dir() else ROOT / "scripts"


def test_prod_deployment_and_env_use_current_backend_and_frontend_ports():
    remote = (SCRIPTS / "deploy-prod-remote.sh").read_text()
    env = (ROOT / ".env.prod.example").read_text()
    assert "require_exact PUBLIC_API_PORT 12302" in remote
    assert "require_exact PUBLIC_WEB_PORT 12303" in remote
    assert "require_exact BACKEND_INTERNAL_URL http://127.0.0.1:12302" in remote
    assert "PUBLIC_API_PORT=12302" in env
    assert "PUBLIC_WEB_PORT=12303" in env
    assert "TRANSPORT_API_INTERNAL_URL=http://127.0.0.1:12302" in env


def _env_values(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key] = value
    return values


def test_env_example_satisfies_every_remote_require_exact():
    """`deploy-prod.sh`가 복사하라고 안내하는 예시가 원격 배포의 정확 일치 검사를 모두 통과한다."""
    remote = (SCRIPTS / "deploy-prod-remote.sh").read_text()
    required = re.findall(r"^require_exact (\w+) (\S+)$", remote, re.MULTILINE)
    assert len(required) >= 10, required  # 파서가 스크립트 모양을 놓치면 아무것도 재지 않는다.
    env = _env_values((ROOT / ".env.prod.example").read_text())
    mismatched = {name: (env.get(name), value) for name, value in required if env.get(name) != value}
    assert not mismatched, mismatched
    assert env.get("SCHEDULER_SAFETY_BUFFER_SECONDS") == "120"
    assert env.get("NEXT_PUBLIC_API_BASE_URL") == ""


def test_operational_tools_do_not_default_to_the_retired_api_port():
    """#90 이후 API는 12302다. 운영 스크립트와 관리 UI 서버 코드의 기본값이 옛 14001로 가지 않는다."""
    admin = ROOT / "packages/kor-travel-transport-admin/frontend"
    sources = [*SCRIPTS.rglob("*"), *(admin / "lib").rglob("*"), *(admin / "app").rglob("*")]
    scanned = [path for path in sources if path.is_file() and path.suffix in {".py", ".sh", ".ts", ".tsx", ".mjs", ".js"}]
    assert any(path.name == "upstream.ts" for path in scanned), "관리 UI lib을 찾지 못했다"
    stale = [str(path) for path in scanned if "127.0.0.1:14001" in path.read_text(encoding="utf-8", errors="ignore")]
    assert not stale, stale


def test_gateway_and_admin_capability_use_current_api_port():
    gateway = (ROOT / "deploy/transport-admin/api-gateway.conf.template").read_text()
    admin = (SCRIPTS / "deploy-transport-admin-prod.sh").read_text()
    locations = dict(re.findall(r"^    location ([^\n]+) \{\n(.*?)^    }", gateway, re.MULTILINE | re.DOTALL))
    assert {
        "= /health", "= /readyz", "^~ /v1/service/exports/", "= /mcp",
        "~ ^/v1/transport/rail/general/(catalog|stations|timetable|guide)$",
    } <= locations.keys()
    assert any(location.startswith("~ ^/v1/transport/(") for location in locations)
    # export 동시 상한 거절만 내는 내부 named location은 upstream을 부르지 않는다.
    for busy in ("@transport_export_busy", "@transport_fuel_history_busy"):
        assert re.findall(r"^\s*proxy_pass (\S+);", locations.pop(busy), re.MULTILINE) == []
    # 중첩 location(export 안의 상세 시트 몫)은 proxy 설정을 물려받지 않아 자기 proxy_pass를 갖는다. 바깥 block에서
    # 떼어 내 각각 따로 본다(바깥·중첩 모두 현재 port로 정확히 하나).
    nested_pattern = re.compile(r"^        location ([^\n]+) \{\n(.*?)^        }\n?", re.MULTILINE | re.DOTALL)
    nested: dict[str, str] = {}
    for location in list(locations):
        found = dict(nested_pattern.findall(locations[location]))
        if found:
            nested.update({f"{location} > {inner}": block for inner, block in found.items()})
            locations[location] = nested_pattern.sub("", locations[location])
    assert any(name.startswith("^~ /v1/service/exports/ > ~ ") for name in nested), nested.keys()
    locations.update(nested)
    for location, block in locations.items():
        # 공개 장소 조회만 같은 upstream의 고정 경로에 판정한 limit을 마지막 query로 붙인다.
        expected = ("http://127.0.0.1:12302/v1/transport/features/places?$args&limit=$transport_places_limit"
                    if location == "= /v1/transport/features/places" else "http://127.0.0.1:12302")
        assert re.findall(r"^\s*proxy_pass (\S+);", block, re.MULTILINE) == [expected], location
    assert "http://127.0.0.1:12302/v1/transport/admin/place-locations/capability" in admin
    assert "127.0.0.1:14001" not in gateway + admin


def test_shared_and_admin_defaults_follow_current_role_ports():
    shared = yaml.load((ROOT / "docker-compose.shared.yml").read_text(), Loader=_ComposeLoader)["services"]
    admin = yaml.load((ROOT / "docker-compose.transport-admin.yml").read_text(), Loader=_ComposeLoader)["services"]
    backend_command = shared["backend"]["command"]
    assert backend_command[backend_command.index("--port") + 1] == "${PUBLIC_API_PORT:-12302}"
    assert shared["frontend"]["environment"]["BACKEND_INTERNAL_URL"] == "http://127.0.0.1:${PUBLIC_API_PORT:-12302}"
    assert admin["transport-admin-web"]["environment"]["TRANSPORT_API_INTERNAL_URL"] == "${TRANSPORT_API_INTERNAL_URL:-http://127.0.0.1:12302}"


@pytest.mark.skipif(os.name == "nt", reason="셸 명령")
@pytest.mark.parametrize("standalone", [True, False])
@pytest.mark.parametrize(("compose", "service", "port", "legacy"), [
    ("shared", "frontend", "12303", "next start"),
    ("transport-admin", "transport-admin-web", "12305", "npm run start --"),
    ("fuel", "fuel-web", "12308", "npm run start --"),
    ("ev", "ev-web", "12310", "npm run start --"),
])
def test_the_image_decides_how_each_web_starts(tmp_path, compose, service, port, legacy, standalone):
    command = yaml.load((ROOT / f"docker-compose.{compose}.yml").read_text(), Loader=_ComposeLoader)["services"][service]["command"]
    tools = tmp_path / "node_modules/.bin"
    tools.mkdir(parents=True)
    for name in ("node", "npm", "next"):
        (tools / name).write_text(f'#!/bin/sh\necho "$$ ${{HOSTNAME-}} ${{PORT-}} {name} $*"\n')
        (tools / name).chmod(0o755)
    if standalone:
        (tmp_path / "server.js").touch()
    process = subprocess.Popen(command, cwd=tmp_path, env={"PATH": f"{tools}:{os.environ['PATH']}"}, stdout=subprocess.PIPE, text=True)
    pid, host, used_port, started = process.communicate(timeout=20)[0].strip().split(" ", 3)
    # exec로 넘겨야 컨테이너의 첫 프로세스가 종료 신호를 직접 받는다.
    assert (process.returncode, int(pid)) == (0, process.pid)
    if standalone:
        assert (host, used_port, started) == ("0.0.0.0", port, "node server.js")
    else:
        assert started == f"{legacy} --hostname 0.0.0.0 --port {port}"


def test_admin_deploy_uses_existing_project_without_removing_other_roles():
    script = (SCRIPTS / "deploy-transport-admin-prod.sh").read_text()
    assert "--project-name kor-travel-transport " in script
    assert "--project-name kor-travel-transport-admin" not in script
    prepared, *commands = [
        line for line in script.splitlines() if line.startswith("TRANSPORT_ADMIN_RELEASE_SHA=")
    ]
    # 비밀번호 저장소 관문이 새 이미지를 봐야 하므로 관리 웹을 먼저 빌드한다. 컨테이너를 바꾸는 명령은 하나다.
    assert prepared.endswith(" build transport-admin-web")
    assert len(commands) == 1
    assert commands[0].endswith("transport-api-gateway transport-admin-web")
    assert "--remove-orphans" not in commands[0]
    assert " down" not in commands[0]


def test_parking_callback_has_a_separate_listener_and_login_is_local():
    shared = yaml.load((ROOT / "docker-compose.shared.yml").read_text(), Loader=_ComposeLoader)["services"]
    admin = yaml.load((ROOT / "docker-compose.transport-admin.yml").read_text(), Loader=_ComposeLoader)["services"]
    backend = shared["backend"]
    assert backend["environment"]["TRANSPORT_LOGIN_LOOPBACK_ONLY"] == "true"
    assert backend["command"][backend["command"].index("--forwarded-allow-ips") + 1] == "127.0.0.1"
    mount = "./deploy/transport-admin/parking-callback.conf:/etc/nginx/conf.d/parking-callback.conf:ro"
    assert mount in admin["transport-api-gateway"]["volumes"]
    assert "listen 0.0.0.0:12311;" in (ROOT / "deploy/transport-admin/parking-callback.conf").read_text()
    for name in ("docker-compose.yml", "docker-compose.live.yml"):
        config = yaml.load((ROOT / name).read_text(), Loader=_ComposeLoader)
        assert all(port.startswith("127.0.0.1:") for port in config["services"]["backend"]["ports"])
