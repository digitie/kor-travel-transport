#!/usr/bin/env python3
"""공개·export gateway(12301)와 공개 유가·충전소 gateway(12307·12309)의 실제 nginx 동작 probe.

운영 이미지와 같은 방식으로 세 template을 띄운다.
- 12301: compose의 `nginx:1.30-alpine@sha256:…`(아래 NGINX_IMAGE와 같은 값)에 template과 `19-export-allowlist.sh`를
  같은 위치로 mount한다.
- 12307·12309: 각 공개 웹의 `Dockerfile.gateway`를 template 하나만 든 빌드 문맥으로 빌드한다(FROM이 같은
  tag@digest다). 운영 compose(`docker-compose.fuel.yml` gateway `mem_limit: 64m`·`memswap_limit: 65m`)와 같은
  `--memory 64m --memory-swap 65m`(swap 1MiB — systemd cgroup driver에서 `==`은 swap 무제한으로 풀린다)으로 띄우고
  유가 시험 끝에 cgroup memory.peak를 잰다.
세 경우 모두 공식 entrypoint로 원본을 렌더링해 `nginx -t`를 실행하고, loopback 127.0.0.1:12302의 데이터 대역으로 동작을 확인한다.
인증 확인 주소만 별도 loopback 대역으로 바꾼다. loopback 수신 주소·포트·DNS·확인 주소·합성 지도 증명 외의 치환은 허용하지 않는다.

stub과 gateway는 운영처럼 host network를 쓴다(Linux Docker 엔진 필요: CI runner·WSL). 네트워크는
이미지 pull만 쓴다. 실행: `python3 scripts/gateway-probe.py` (12301·12302·12307·12309가 비어 있어야 한다).
12307의 "직접 호출"(HAProxy를 거친 외부 주소) 대역은 source 주소를 127.0.0.2로 묶어 만든다(127.0.0.1만 BFF key다).
환경 문제(port 사용 중·pull·build·기동 실패)는 `SETUP FAIL`, 동작 불일치는 `FAIL`로 표시하고 둘 다 exit 1이다.
확인 항목은 docs/runbooks/request-timing-logs.md "공개 gateway 가드레일"·"CI 검증"과 같다.
"""
from __future__ import annotations

import argparse
import base64
import difflib
import gzip
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

ROOT = Path(__file__).resolve().parents[1]
ADMIN_TEMPLATE = ROOT / "deploy/transport-admin/api-gateway.conf.template"
ADMIN_ALLOWLIST = ROOT / "deploy/transport-admin/19-export-allowlist.sh"
ADMIN_COMPOSE = ROOT / "docker-compose.transport-admin.yml"
FUEL_TEMPLATE = ROOT / "deploy/transport-fuel/api-gateway.conf.template"
FUEL_DOCKERFILE = ROOT / "deploy/transport-fuel/Dockerfile.gateway"
EV_TEMPLATE = ROOT / "deploy/transport-ev/api-gateway.conf.template"
EV_DOCKERFILE = EV_TEMPLATE.with_name("Dockerfile.gateway")
UPSTREAM_PORT = 12302
FUEL_ORIGIN = "https://fuel.digitie.mywire.org"
TEMP_FILE_WARNING = "buffered to a temporary file"
# compose·fuel Dockerfile·backend/Dockerfile.dagster-gateway가 쓰는 것과 같은 tag@digest다(common 권장안 nginx 안정 줄,
# multi-arch index digest). 셋 중 하나만 바꾸면 아래 첫 check가 실패한다.
NGINX_TAG = "nginx:1.30-alpine"
NGINX_IMAGE = NGINX_TAG + "@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce"
# 운영 export 동시 상한·공개 유가 places 동시 상한(template과 같은 값이어야 한다).
EXPORT_CONN_LIMIT = 6
# 상세 시트 export(공항 출도착·주차, 역 시간표, 주유소 가격 분포)의 별도 동시 상한.
EXPORT_DETAIL_CONN_LIMIT = 8
EXPORT_DETAIL_PATHS = ("/v1/service/exports/airports/GMP/flights", "/v1/service/exports/airports/GMP/parking",
                       "/v1/service/exports/rail-stations/%EC%84%9C%EC%9A%B8%7C2%ED%98%B8%EC%84%A0%2F1/timetable",
                       "/v1/service/exports/rail-stations/%EC%84%9C%EC%9A%B8%7C2%ED%98%B8%EC%84%A0%2F1/detail",
                       "/v1/service/exports/fuel-stations/A0000001/price-distribution")
FUEL_BFF_CONN_LIMIT = 16
FUEL_DIRECT_CONN_LIMIT = 8
# 장기 유가 추이 동시 상한(12307은 BFF·직접 호출 합계 한 key, 12301은 listener 전체). template·backend와 같은 값이어야 한다.
HISTORY = "/v1/transport/fuel/statistics/history"
FUEL_HISTORY_CONN_LIMIT = 4
ADMIN_HISTORY_CONN_LIMIT = 2
HISTORY_ETAG = 'W/"probe-history"'
# 1년·모든 유종(약 1,825점) 비압축 약 0.42MB, 상한 5유종×400점 약 0.46MB.
HISTORY_BODY = 470_000
FUEL_MEMORY = "64m"
# 운영 compose의 memswap_limit = mem_limit + 1m 계약과 같게 둔다.
FUEL_MEMORY_SWAP = "65m"
SLOW_SECONDS = 3.0
BFF_ADDR = "127.0.0.1"
DIRECT_ADDR = "127.0.0.2"
# gzip으로 거의 줄지 않는 채움 문자(멈춘 클라이언트 시험이 실제로 쓰기를 막히게 한다).
FILLER = base64.b64encode(os.urandom(6_100_000))

FAILURES: list[str] = []


class SetupFailure(Exception):
    """probe 대상이 아니라 실행 환경(port·pull·build·기동)이 실패했다."""


def check(name: str, condition: bool, detail: object = "") -> None:
    print(("PASS " if condition else "FAIL ") + name + ("" if condition else f" :: {detail}"), flush=True)
    if not condition:
        FAILURES.append(name)


# ---------------------------------------------------------------- stub upstream (backend 12302 대역)

class Recorder:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[dict] = []

    def add(self, item: dict) -> None:
        with self.lock:
            self.requests.append(item)

    def count(self) -> int:
        with self.lock:
            return len(self.requests)

    def last(self) -> dict:
        with self.lock:
            return self.requests[-1]


RECORDER = Recorder()
CHECKS = Recorder()
AUTH_PORTS: dict[int, str] = {}
SLOW_POST = threading.Event()
REVOKED = threading.Event()


def credentials(app: str, source: str) -> tuple[str, str]:
    if app == "fuel" and source == DIRECT_ADDR:
        return "Authorization", "Bearer probe-android"
    return "Cookie", f"__Host-kt-{app}=probe-{app}-session-0123456789abcdef"


def map_proof(app: str) -> str:
    # 고정된 시험 대역 값이다. 호스트의 서버 설정을 사용하지 않는다.
    return f"synthetic-{app}-read-proof-" + "a" * 32


class SessionStub(BaseHTTPRequestHandler):
    """확인 요청에 원래 질의·본문·임의 헤더가 있으면 거절한다."""

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        allowed = {"host", "connection", "cookie", "authorization", "origin"}
        valid = (set(k.lower() for k in self.headers) <= allowed
                 and self.headers.get("Host") == "127.0.0.1")
        status = 401
        for app in ("ev", "fuel"):
            if self.path != f"/map-auth/{app}/check":
                continue
            cookie = self.headers.get_all("Cookie") or []
            bearer = self.headers.get_all("Authorization") or []
            if cookie and not bearer:
                for value, code in ((f"probe-{app}-session-0123456789abcdef", 204), ("wrong", 200), ("created", 201), ("partial", 206), ("outage", 503), ("redirect", 302)):
                    if cookie == [f"__Host-kt-{app}={value}"]:
                        status = code
            if not cookie and app == "fuel" and bearer == ["Bearer probe-android"]:
                status = 204
        if REVOKED.is_set():
            status = 401
        CHECKS.add({"valid": valid, "status": status})
        self.send_response(status if valid else 400)
        self.send_header("Set-Cookie", "never=reflect")
        self.send_header("Content-Length", "0")
        self.end_headers()



class StubServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def handle_error(self, request, client_address) -> None:
        # gateway가 멈춘 클라이언트를 끊으면 stub 쓰기가 broken pipe로 끝난다. 정상이다.
        pass


class Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_my_car(self) -> None:
        """내 차는 지도 증명 없이 Bearer 하나만 전달돼야 한다."""
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        RECORDER.add({"path": self.path, "method": self.command, "body": body.decode(),
                      "headers": sorted(k.lower() for k in self.headers),
                      "bearer": self.headers.get_all("Authorization") or []})
        self.send_response(200)
        self.send_header("Set-Cookie", "never=reflect")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_PATCH = do_DELETE = do_my_car  # noqa: N815

    def log_message(self, *args) -> None:
        pass

    def verified_map(self, app: str) -> bool:
        return (self.headers.get_all("X-Transport-Map-Client") == [app]
                and self.headers.get_all("X-Transport-Read-Proof") == [map_proof(app)])

    def has_credentials(self) -> bool:
        return any(k.lower() in {"authorization", "cookie", "x-service-token", "x-transport-admin-token", "x-ktt-api-key",
                                 "x-kor-travel-transport-admin-proxy-secret", "proxy-authorization"}
                   for k in self.headers)

    def do_POST(self) -> None:  # noqa: N802
        if self.path.startswith("/v1/my-car/"):
            self.do_my_car()
            return
        if self.has_credentials() or (self.path == "/v1/transport/fuel/nearby" and not self.verified_map("fuel")):
            self.send_error(400)
            return
        payload = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        seen = {"path": self.path, "method": self.command, "body": payload.decode(),
                "content_type": self.headers.get("Content-Type")}
        RECORDER.add(seen)
        if SLOW_POST.is_set():
            time.sleep(SLOW_SECONDS)
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/v1/my-car/"):
            self.do_my_car()
            return
        parts = urlsplit(self.path)
        if (parts.path.startswith(("/v1/transport/fuel/", "/v1/transport/ev/", "/v1/transport/features/"))
                and self.has_credentials()):
            self.send_error(400)
            return
        # 12301도 같은 조회를 사용한다. 지도 증명·표지가 제시되면 둘을 경로와 대조한다.
        if "X-Transport-Map-Client" in self.headers or "X-Transport-Read-Proof" in self.headers:
            if parts.path not in ("/health", "/readyz") and not self.verified_map(
                    "ev" if parts.path.startswith("/v1/transport/ev/") else "fuel"):
                self.send_error(403)
                return
        params = dict(parse_qsl(parts.query, keep_blank_values=True))  # 같은 이름은 마지막 값(Starlette와 같다)
        seen = {
            "path": parts.path,
            "query": parts.query,
            "limit": params.get("limit"),
            "kind": params.get("kind"),
            "listener": self.headers.get_all("X-Transport-Listener") or [],
            "map_client": self.headers.get_all("X-Transport-Map-Client") or [],
            "xff": self.headers.get_all("X-Forwarded-For") or [],
        }
        if parts.path.startswith("/v1/transport/ev/"):
            seen["headers"] = sorted(k.lower() for k in self.headers)
            seen["method"] = self.command
        if parts.path == "/v1/ops/live":
            seen.update({
                "upgrade": self.headers.get("Upgrade"),
                "connection": self.headers.get("Connection"),
                "origin": self.headers.get("Origin"),
                "subprotocol": self.headers.get("Sec-WebSocket-Protocol"),
                "admin_header_present": any("admin" in name.lower() or name.lower().startswith("x-kor-travel-transport-") for name in self.headers),
            })
            RECORDER.add(seen)
            self.send_response(101)
            self.send_header("Connection", "Upgrade")
            self.send_header("Upgrade", "websocket")
            self.send_header("Sec-WebSocket-Protocol", "kt-ops-live.v1")
            self.send_header("Server-Timing", "internal;dur=1")
            self.end_headers()
            self.close_connection = True
            return
        RECORDER.add(seen)
        if parts.path.endswith("/slow") or "slow" in params:
            time.sleep(SLOW_SECONDS)
        status = 200
        headers = {"Content-Type": "application/json", "Server-Timing": "app;dur=1.0, sql;dur=0.5"}
        if parts.path.startswith("/v1/transport/ev/"):
            headers.update({"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Credentials": "true",
                            "Set-Cookie": "probe=1"})
        # backend처럼 places 200에 실제로 받은(마지막) limit을 X-Limit-Applied로 돌려준다(main.py places route).
        if parts.path == "/v1/transport/features/places" and params.get("limit"):
            headers["X-Limit-Applied"] = params["limit"]
            # backend CORS가 Expose를 보내게 바뀌어도 12307이 숨겨 한 줄만 나가는지 본다.
            headers["Access-Control-Expose-Headers"] = "X-Upstream-Only"
        if parts.path == HISTORY and self.headers.get("If-None-Match") == HISTORY_ETAG:
            # backend처럼 같은 ETag면 본문 없는 304(ETag·Cache-Control 포함)다.
            self.send_response(304)
            self.send_header("ETag", HISTORY_ETAG)
            self.send_header("Cache-Control", "private, no-cache")
            self.end_headers()
            return
        if parts.path.endswith("/backend-busy") or params.get("status") == "503":
            status, headers["Retry-After"] = 503, "60"
        elif params.get("status") == "429":
            status, headers["Retry-After"] = 429, "7"
        body = json.dumps({"stub": True, **seen}).encode()
        big = int(params["big"]) if params.get("big", "").isdigit() else 0
        if big:
            body = body[:-1] + b',"pad":"' + FILLER[:max(0, big - len(body) - 16)] + b'"}'
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def start_stub(port=UPSTREAM_PORT, handler=Stub) -> StubServer:
    server = StubServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ---------------------------------------------------------------- docker helpers

def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def port_free(port: int) -> bool:
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def compose_image() -> str:
    text = ADMIN_COMPOSE.read_text(encoding="utf-8")
    block = text.split("  transport-api-gateway:", 1)[1].split("\n  transport-admin-web:", 1)[0]
    return re.search(r"^\s+image:\s*\"?([^\s\"]+)", block, re.M).group(1)


def dockerfile_image(path: Path = FUEL_DOCKERFILE) -> str:
    return re.search(r"^FROM\s+(\S+)", path.read_text(encoding="utf-8"), re.M).group(1)


def pull(image: str) -> None:
    if not run(["docker", "image", "inspect", image]).returncode:
        return
    for attempt in (1, 2):
        result = run(["docker", "pull", "--platform", "linux/amd64", "-q", image])
        if not result.returncode:
            return
        if attempt == 1:
            time.sleep(5)
    raise SetupFailure(f"docker pull {image}: {result.stderr.strip()}")


class Gateway:
    def __init__(self, name: str, image: str, port: int, port_var: str, template: Path,
                 run_args: list[str]) -> None:
        self.name, self.image, self.port, self.port_var = name, image, port, port_var
        self.template, self.run_args = template, run_args
        self.container = f"gateway-probe-{name}-{uuid.uuid4().hex[:12]}"

    def base_args(self) -> list[str]:
        credentials = []
        if self.name in ("ev", "fuel"):
            credentials = ["-e", f"TRANSPORT_{self.name.upper()}_MAP_TOKEN={map_proof(self.name)}"]
        return ["--pull=never", "--platform", "linux/amd64", "--network", "host", *credentials, "-e", f"{self.port_var}={self.port}", *self.run_args]

    def nginx_t(self) -> subprocess.CompletedProcess:
        return run(["docker", "run", "--rm", *self.base_args(), self.image, "nginx", "-t"])

    def start(self, auth_port: int) -> None:
        # nginx -t는 원본을 검사하고, 실행 사본의 수신 주소와 인증 대역은 loopback으로 한정한다.
        setup = """export NGINX_ENVSUBST_TEMPLATE_DIR=/tmp/probe-templates
mkdir "$NGINX_ENVSUBST_TEMPLATE_DIR"
file=$NGINX_ENVSUBST_TEMPLATE_DIR/default.conf.template
sed 's/listen 0[.]0[.]0[.]0:/listen 127.0.0.1:/' /etc/nginx/templates/default.conf.template > "$file"
grep -Fq 'listen 127.0.0.1:' "$file"
"""
        if self.name in ("fuel", "ev"):
            AUTH_PORTS[self.port] = self.name
            local = f"http://127.0.0.1:{auth_port}/map-auth/{self.name}/check"
            old = f"http://127[.]0[.]0[.]1:12302/map-auth/{self.name}/check"
            self.local_check = local
            setup += (f"sed -i 's#{old}#{local}#' $file\n"
                      f"grep -Fq 'proxy_pass {local};' $file\n")
        setup += "! grep -q 'proxy_pass https:' $file || exit 1\nexec /docker-entrypoint.sh nginx -g 'daemon off;'"
        args = ["--entrypoint", "/bin/sh", self.image, "-ec", setup]
        result = run(["docker", "run", "-d", "--name", self.container, *self.base_args(), *args])
        if result.returncode:
            raise SetupFailure(f"{self.name} 시작 실패: {result.stderr}")
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                if request(self.port, "/health")[0] == 200:
                    return
            except OSError:
                pass
            time.sleep(0.2)
        raise SetupFailure(f"{self.name} health 대기 실패: {self.logs()}")

    def rendered(self) -> str:
        return run(["docker", "exec", self.container, "cat", "/etc/nginx/conf.d/default.conf"]).stdout

    def logs(self) -> tuple[str, str]:
        result = run(["docker", "logs", self.container])
        return result.stdout, result.stderr

    def memory(self) -> tuple[int | None, bool, int]:
        peak = run(["docker", "exec", self.container, "cat", "/sys/fs/cgroup/memory.peak"]).stdout.strip()
        oom = run(["docker", "inspect", "-f", "{{.State.OOMKilled}}", self.container]).stdout.strip() == "true"
        workers = run(["docker", "exec", self.container, "sh", "-c", "ps -o args | grep -c '[n]ginx: worker'"])
        return (int(peak) if peak.isdigit() else None), oom, int(workers.stdout.strip() or 0)

    def memory_now(self) -> str:
        stat = run(["docker", "exec", self.container, "sh", "-c",
                    "cat /sys/fs/cgroup/memory.current; grep -E '^(anon|sock|kernel|file) ' /sys/fs/cgroup/memory.stat"])
        rows = stat.stdout.split()
        if not rows or not rows[0].isdigit():
            return "unavailable"
        parts = [f"current={int(rows[0]) / 1048576:.1f}MiB"]
        parts += [f"{key}={int(value) / 1048576:.1f}MiB" for key, value in zip(rows[1::2], rows[2::2])]
        return " ".join(parts)

    def stop(self) -> None:
        run(["docker", "rm", "-f", self.container])


def request(port: int, path: str, headers: list[tuple[str, str]] | None = None,
            method: str = "GET", source: str = BFF_ADDR, payload: bytes | None = None, *, login: bool = True) -> tuple[int, dict[str, list[str]], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30, source_address=(source, 0))
    try:
        conn.putrequest(method, path, skip_accept_encoding=True)
        if login and port in AUTH_PORTS and method != "OPTIONS" and path not in ("/health", "/readyz"):
            conn.putheader(*credentials(AUTH_PORTS[port], source))
        for key, value in headers or []:
            conn.putheader(key, value)
        if payload is not None:
            conn.putheader("Content-Length", str(len(payload)))
        conn.endheaders(payload)
        response = conn.getresponse()
        body = response.read()
        merged: dict[str, list[str]] = {}
        for key, value in response.getheaders():
            merged.setdefault(key.lower(), []).append(value)
        return response.status, merged, body
    finally:
        conn.close()


def upstream_after(port: int, path: str, headers=None):
    before = RECORDER.count()
    status, response_headers, body = request(port, path, headers)
    called = RECORDER.count() > before
    return status, response_headers, body, (RECORDER.last() if called else None)


def concurrent(port: int, path: str, count: int, headers=None, source: str = BFF_ADDR):
    with ThreadPoolExecutor(max_workers=count) as pool:
        futures = []
        for index in range(count):
            futures.append(pool.submit(request, port, path, headers, "GET", source))
            if index < count - 1:
                time.sleep(0.02)
        return [future.result() for future in futures]


def problem_of(body: bytes) -> dict:
    try:
        value = json.loads(body)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


# ---------------------------------------------------------------- 공통 시험

def check_render(gw: Gateway) -> None:
    expected = gw.template.read_text(encoding="utf-8").replace("${" + gw.port_var + "}", str(gw.port))
    if gw.name in ("fuel", "ev"):
        expected = expected.replace("${TRANSPORT_" + gw.name.upper() + "_MAP_TOKEN}", map_proof(gw.name))
    expected = expected.replace("listen 0.0.0.0:", "listen 127.0.0.1:")
    rendered = gw.rendered()
    if gw.name in ("fuel", "ev"):
        expected = expected.replace(f"http://127.0.0.1:12302/map-auth/{gw.name}/check", gw.local_check)
    diff = "".join(difflib.unified_diff(expected.splitlines(True), rendered.splitlines(True),
                                        "template(포트·시험 확인 주소)", "entrypoint 렌더링"))
    check(f"{gw.name}: entrypoint 렌더링 = template에서 ${{{gw.port_var}}} 및 시험 설정 치환", rendered == expected,
          "\n" + diff[:4000])
    check(f"{gw.name}: 렌더링에 남은 ${{...}} 없음", "${" not in rendered)


def check_limit_cap(gw: Gateway, path: str, extra: dict[str, str] | None = None) -> None:
    cases = [("", "900"), ("?limit=5000", "900"), ("?limit=901", "900"), ("?limit=300", "300"),
             ("?limit=900", "900"), ("?limit=10&limit=5000", "10"), ("?bbox=1,2,3,4", "900")]
    for query, expected in cases:
        # 클라이언트가 요청 header로 X-Limit-Applied를 보내도 응답 값은 backend(stub)가 받은 limit 하나다.
        status, headers, _, seen = upstream_after(gw.port, path + query, [("X-Limit-Applied", "5000")])
        ok = status == 200 and seen is not None and seen["limit"] == expected
        if ok and extra:
            ok = all(seen.get(key) == value for key, value in extra.items())
        check(f"{gw.name}: {path}{query or ' (limit 생략)'} → upstream 마지막 limit={expected}", ok, seen)
        check(f"{gw.name}: {path}{query or ' (limit 생략)'} → 응답 X-Limit-Applied=[{expected}] 하나(gateway 통과)",
              status == 200 and headers.get("x-limit-applied") == [expected], headers.get("x-limit-applied"))
    for query in ("?limit=abc", "?limit=0", "?limit=-1", "?limit=0300", "?limit=%35000", "?limit=5.0"):
        status, headers, body, seen = upstream_after(gw.port, path + query)
        problem = problem_of(body)
        ok = (status == 422 and seen is None and "x-limit-applied" not in headers
              and headers.get("content-type", [""])[0].startswith("application/problem+json")
              and set(problem) == {"type", "title", "status", "detail", "instance", "code"}
              and problem.get("status") == 422 and problem["code"] == "VALIDATION_ERROR" and problem.get("instance") == path)
        check(f"{gw.name}: {path}{query} → 422 problem+json 여섯 항목, upstream 미호출", ok,
              (status, headers.get("content-type"), body[:200], seen))


def check_listener(gw: Gateway, paths: list[str]) -> None:
    variants = [
        [],
        [("X-Transport-Listener", "admin")],
        [("x-transport-listener", "admin"), ("X-Transport-Listener", "internal")],
    ]
    for path in paths:
        for sent in variants:
            status, _, _, seen = upstream_after(gw.port, path, sent)
            ok = status == 200 and seen is not None and seen["listener"] == ["public"]
            label = ",".join(value for _, value in sent) or "없음"
            check(f"{gw.name}: {path} 클라이언트 표지({label}) → upstream X-Transport-Listener=[public]", ok, seen)


def check_server_timing(gw: Gateway, hidden: list[str], kept: list[str]) -> None:
    for path in hidden:
        status, headers, _ = request(gw.port, path)
        check(f"{gw.name}: {path} Server-Timing 숨김", status == 200 and "server-timing" not in headers,
              (status, headers.get("server-timing")))
    for path in kept:
        status, headers, _ = request(gw.port, path)
        check(f"{gw.name}: {path} Server-Timing 유지", status == 200 and "server-timing" in headers,
              (status, headers))


def check_access_log(gw: Gateway, with_gz: bool) -> None:
    stdout, _ = gw.logs()
    lines = [line for line in stdout.splitlines() if line and not line.startswith("/docker-entrypoint")
             and "Configuration complete" not in line and not re.match(r"^\d\d-", line)]
    pattern = re.compile(
        r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d \S+ "(GET|HEAD|OPTIONS|POST|PUT|PATCH|DELETE) [^"? ]*" \d{3} \d+ '
        r"rt=\d+\.\d{3} uct=\S+ uht=\S+ urt=\S+ ust=\S+" + (r" gz=\S+" if with_gz else "") + "$")
    bad = [line for line in lines if not pattern.match(line)]
    check(f"{gw.name}: access log 모든 줄이 timing 형식", bool(lines) and not bad, bad[:3] or "로그 없음")
    check(f"{gw.name}: access log에 query·cursor 값 없음", not any("SECRET" in line or "?" in line for line in lines),
          [line for line in lines if "SECRET" in line][:2])
    check(f"{gw.name}: /health와 /readyz는 access log에 남지 않음", not any('"GET /health"' in line or '"GET /readyz"' in line for line in lines))
    rejected = [line for line in lines if '" 422 ' in line]
    check(f"{gw.name}: 422 거절 줄은 uct=- (upstream 미호출)",
          bool(rejected) and all(" uct=- " in line for line in rejected), rejected[:2])


def history_busy_ok(gw: Gateway, label: str, headers: dict, body: bytes, cors: bool) -> None:
    problem = problem_of(body)
    ok = (headers.get("retry-after") == ["2"]
          and headers.get("content-type", [""])[0].startswith("application/problem+json")
          and set(problem) == {"type", "title", "status", "detail", "instance", "code"}
          and problem.get("status") == 429 and problem["code"] == "RATE_LIMITED" and problem.get("instance") == HISTORY)
    if cors:
        ok = ok and (headers.get("access-control-allow-origin") == [FUEL_ORIGIN]
                     and "Retry-After" in (headers.get("access-control-expose-headers") or [""])[0])
    check(f"{gw.name}: {label} 429는 Retry-After 2 + problem+json 여섯 항목" + (" + CORS" if cors else ""), ok,
          (headers, body[:300]))


def check_history_cap(gw: Gateway, label: str, limit: int, sources: tuple[str, ...] = (BFF_ADDR,),
                      cors: bool = False) -> None:
    """추이 동시 limit+1건(주소를 번갈아) → 200 limit건·429 1건(gateway 거절). 주소가 여러 개여도 한 상한이다."""
    headers = [("Origin", FUEL_ORIGIN)] if cors else None
    with ThreadPoolExecutor(max_workers=limit + 1) as pool:
        futures = []
        for index in range(limit + 1):
            futures.append(pool.submit(request, gw.port, f"{HISTORY}?slow=1", headers, "GET", sources[index % len(sources)]))
            time.sleep(0.02)
        results = [future.result() for future in futures]
    statuses = sorted(status for status, _, _ in results)
    check(f"{gw.name}: 추이 {label} 동시 {limit + 1}건 → 200 {limit}건·429 1건", statuses == [200] * limit + [429],
          statuses)
    for status, response_headers, body in results:
        if status == 429:
            history_busy_ok(gw, f"추이 {label} 상한", response_headers, body, cors)
    if cors:
        allowed = [response_headers.get("access-control-allow-origin") for status, response_headers, _ in results
                   if status == 200]
        check(f"{gw.name}: 추이 {label} 200 모두 CORS 허용 origin", allowed == [[FUEL_ORIGIN]] * limit, allowed)


def check_history_body(gw: Gateway, encodings: tuple[str, ...]) -> None:
    for encoding in encodings:
        status, headers, body = request(gw.port, f"{HISTORY}?big={HISTORY_BODY}", [("Accept-Encoding", encoding)])
        ok = status == 200
        if encoding == "gzip":
            ok = ok and headers.get("content-encoding") == ["gzip"]
            body = gzip.decompress(body) if ok else body
        check(f"{gw.name}: 추이 {HISTORY_BODY} bytes 본문({encoding}) 전체 수신", ok and len(body) >= HISTORY_BODY - 64,
              (status, headers.get("content-encoding"), len(body)))


def check_history_log(gw: Gateway, minimum: int) -> None:
    stdout, stderr = gw.logs()
    rejected = [line for line in stdout.splitlines() if f'"GET {HISTORY}" 429 ' in line]
    gateway_busy = [line for line in rejected if " uct=- " in line and re.search(r" ust=-( |$)", line)]
    backend_busy = [line for line in rejected if re.search(r" ust=429( |$)", line) and " uct=- " not in line]
    check(f"{gw.name}: 추이 429 줄은 gateway 상한(uct=- ust=-) {minimum}건 이상 + backend 전달(ust=429) 1건",
          len(gateway_busy) >= minimum and len(backend_busy) == 1
          and len(rejected) == len(gateway_busy) + len(backend_busy), rejected[:3])
    check(f"{gw.name}: 오류 로그에 추이 요청 원문을 쓰지 않는다", HISTORY not in stderr)


def check_no_temp_file(gw: Gateway) -> None:
    # 오류 로그가 제한된 공개 지도에서는 실제 렌더링 결과도 확인한다. 버퍼 크기는 설정 시험에서 본다.
    if gw.name == "fuel":
        check("fuel: 지도·추이·주변 검색 임시 파일 차단", gw.rendered().count("proxy_max_temp_file_size 0;") == 3)
    _, stderr = gw.logs()
    warnings = [line for line in stderr.splitlines() if TEMP_FILE_WARNING in line]
    check(f"{gw.name}: '{TEMP_FILE_WARNING}' 경고 없음(temp 지시문 회귀 검출)", not warnings, warnings[:2])


# ---------------------------------------------------------------- gateway별 시험

def probe_admin(gw: Gateway) -> None:
    check_render(gw)
    places = "/v1/transport/features/places"
    check_limit_cap(gw, places)
    check_listener(gw, [places, "/v1/transport/parking-lots", "/v1/transport/fuel/stations", HISTORY])
    check_server_timing(gw, hidden=["/health", "/readyz", places, "/v1/transport/parking-lots",
                                    "/v1/transport/rail/general/catalog", "/mcp", HISTORY],
                        kept=["/v1/service/exports/airports"])

    state = "/v1/service/transport/"
    check("admin: 내부 교통 상태 GET", request(gw.port, state + "status")[0] == 200)
    for dataset in ("fuel-stations", "highway-incidents"):
        path = state + dataset + "/near-batch"
        status, _, _ = request(gw.port, path, method="POST", payload=b"{}")
        check("admin: 근처 일괄 POST", status == 200 and RECORDER.last()["path"] == path)
        check("admin: 일괄 본문 상한", request(gw.port, path, method="POST", payload=b"x" * 16385)[0] == 413)
    check("admin: 다른 교통 POST 거절", request(gw.port, state + "status", method="POST")[0] == 405)

    ws_path = "/v1/ops/live"
    ws_headers = [("Connection", "Upgrade"), ("Upgrade", "websocket"),
                  ("Origin", "https://transport-admin.example.test"),
                  ("Sec-WebSocket-Protocol", "kt-ops-live.v1, test-ticket"),
                  ("X-Transport-Admin-Token", "stub-value"),
                  ("X-Kor-Travel-Transport-Admin-Proxy-Secret", "stub-value"), ("X-Kor-Travel-Transport-Actor", "stub-value"),
                  ("X-Forwarded-For", "10.0.0.1")]
    status, headers, _, seen = upstream_after(gw.port, ws_path, ws_headers)
    check("admin: WebSocket Upgrade·Origin·protocol 전달, 관리자 토큰 제거",
          status == 101 and seen is not None and seen["upgrade"] == "websocket"
          and seen["connection"].lower() == "upgrade" and seen["origin"] == ws_headers[2][1]
          and seen["subprotocol"] == ws_headers[3][1] and not seen["admin_header_present"]
          and seen["xff"] in ([], [""])
          and "server-timing" not in headers)
    for path in (ws_path, ws_path + "/", ws_path + "/events", "/v1/ops/capabilities", "/v1/ops/actions"):
        status, _, _, seen = upstream_after(gw.port, path)
        check(f"admin: 공개 HTTP {path} 차단", status == 404 and seen is None)
    status, _, _ = request(gw.port, ws_path, ws_headers, "POST")
    check("admin: WebSocket 경로의 POST 차단", status == 405)

    # 장기 유가 추이: 정확 일치 location의 동시 상한·429·큰 본문. 상한이 찬 동안에도 다른 공개 읽기는 200이다.
    status, _, _, seen = upstream_after(gw.port, HISTORY + "?scope=sido&scope_key=11&bucket=week")
    check("admin: 추이는 path·query를 그대로 전달", status == 200 and seen is not None and seen["path"] == HISTORY
          and seen["query"] == "scope=sido&scope_key=11&bucket=week", seen)
    check_history_body(gw, ("identity",))
    check_history_cap(gw, "listener", ADMIN_HISTORY_CONN_LIMIT)
    with ThreadPoolExecutor(max_workers=ADMIN_HISTORY_CONN_LIMIT) as pool:
        holders = [pool.submit(request, gw.port, f"{HISTORY}?slow=1") for _ in range(ADMIN_HISTORY_CONN_LIMIT)]
        time.sleep(1.0)
        status, _, _ = request(gw.port, HISTORY)
        check("admin: 추이 몫이 찬 동안 다음 추이 429", status == 429, status)
        check("admin: 추이 몫이 찬 동안 stations 200", request(gw.port, "/v1/transport/fuel/stations")[0] == 200)
        check("admin: 추이 몫이 찬 동안 export 200", request(gw.port, "/v1/service/exports/airports")[0] == 200)
        held = [future.result()[0] for future in holders]
    check(f"admin: 추이 몫을 채운 {ADMIN_HISTORY_CONN_LIMIT}건 200", held == [200] * ADMIN_HISTORY_CONN_LIMIT, held)
    status, headers, body = request(gw.port, f"{HISTORY}?status=429")
    check("admin: backend 추이 429는 바꾸지 않고 전달(Retry-After 7, stub 본문)",
          status == 429 and headers.get("retry-after") == ["7"] and b'"stub": true' in body, (status, headers))
    check_history_log(gw, 2)

    status, _, _, seen = upstream_after(gw.port, "/v1/service/exports/airports?cursor=SECRET",
                                        [("X-Forwarded-For", "10.0.0.1")])
    check("admin: export는 클라이언트 XFF를 지우고 전달", status == 200 and seen and seen["xff"] in ([], [""]), seen)

    size = 1_300_000
    status, _, body = request(gw.port, f"/v1/service/exports/fuel-stations?big={size}")
    check("admin: export 1.3MB 본문 전체 수신", status == 200 and len(body) >= size - 64, (status, len(body)))

    results = concurrent(gw.port, "/v1/service/exports/slow", EXPORT_CONN_LIMIT + 2)
    ok_count = sum(1 for status, _, _ in results if status == 200)
    busy = [(headers, body) for status, headers, body in results if status == 503]
    check(f"admin: export 동시 {EXPORT_CONN_LIMIT + 2}건 → 200 {EXPORT_CONN_LIMIT}건·503 2건",
          ok_count == EXPORT_CONN_LIMIT and len(busy) == 2, [status for status, _, _ in results])
    for headers, body in busy[:1]:
        problem = problem_of(body)
        check("admin: export 503은 Retry-After 10 + problem+json code=EXPORT_BUSY",
              headers.get("retry-after") == ["10"]
              and headers.get("content-type", [""])[0].startswith("application/problem+json")
              and set(problem) == {"type", "title", "status", "detail", "instance", "code"}
              and problem.get("code") == "EXPORT_BUSY" and problem.get("status") == 503
              and problem.get("instance") == "/v1/service/exports/slow", (headers, body[:300]))

    # 상세 시트 경로는 Map paging 몫과 따로 센다: 일괄 몫이 다 찬 동안에도 상세는 200, 상세 몫 초과만 EXPORT_BUSY.
    for path in EXPORT_DETAIL_PATHS:
        status, _, _, seen = upstream_after(gw.port, path, [("X-Forwarded-For", "10.0.0.1")])
        check(f"admin: 상세 export {path} 전달(XFF 지움)", status == 200 and seen is not None
              and seen["xff"] in ([], [""]), (status, seen))
    with ThreadPoolExecutor(max_workers=EXPORT_CONN_LIMIT) as pool:
        holders = [pool.submit(request, gw.port, "/v1/service/exports/slow") for _ in range(EXPORT_CONN_LIMIT)]
        time.sleep(1.0)
        check("admin: 일괄 export 몫이 찬 동안 일괄 다음 요청 503",
              request(gw.port, "/v1/service/exports/fuel-stations")[0] == 503)
        check("admin: 일괄 export 몫이 찬 동안 상세(출도착) 200",
              request(gw.port, EXPORT_DETAIL_PATHS[0])[0] == 200)
        check("admin: 일괄 export 몫이 찬 동안 가격 이력(일괄 몫)도 503",
              request(gw.port, "/v1/service/exports/fuel-stations/A0000001/price-history")[0] == 503)
        held = [future.result()[0] for future in holders]
    check(f"admin: 일괄 몫을 채운 {EXPORT_CONN_LIMIT}건 200", held == [200] * EXPORT_CONN_LIMIT, held)
    results = concurrent(gw.port, EXPORT_DETAIL_PATHS[1] + "?slow=1", EXPORT_DETAIL_CONN_LIMIT + 2)
    detail_busy = [(headers, body) for status, headers, body in results if status == 503]
    check(f"admin: 상세 export 동시 {EXPORT_DETAIL_CONN_LIMIT + 2}건 → 503 2건(EXPORT_BUSY, Retry-After 10)",
          sum(1 for status, _, _ in results if status == 200) == EXPORT_DETAIL_CONN_LIMIT and len(detail_busy) == 2
          and all(headers.get("retry-after") == ["10"] and problem_of(body).get("code") == "EXPORT_BUSY"
                  for headers, body in detail_busy), [status for status, _, _ in results])

    status, headers, body = request(gw.port, "/v1/service/exports/backend-busy")
    check("admin: backend 503은 gateway가 바꾸지 않고 전달(Retry-After 60, stub 본문)",
          status == 503 and headers.get("retry-after") == ["60"] and b'"stub": true' in body,
          (status, headers, body[:120]))

    check_access_log(gw, with_gz=False)
    stdout, _ = gw.logs()
    busy_lines = [line for line in stdout.splitlines() if '"GET /v1/service/exports/slow" 503 ' in line]
    check("admin: export 동시 상한 거절 줄은 uct=-",
          len(busy_lines) == 2 and all(" uct=- " in line for line in busy_lines), busy_lines)
    backend_busy = [line for line in stdout.splitlines() if '"GET /v1/service/exports/backend-busy" 503 ' in line]
    check("admin: backend 503 전달 줄은 ust=503", len(backend_busy) == 1 and " ust=503" in backend_busy[0], backend_busy)
    check_no_temp_file(gw)


def check_nearby(gw: Gateway) -> None:
    path = "/v1/transport/fuel/nearby"
    payload = b'{"latitude":37.543219,"longitude":127.012349,"product_code":"B027"}'
    headers = [("Content-Type", "application/json"), ("Origin", FUEL_ORIGIN)]
    status, response_headers, _ = request(gw.port, path, headers, "POST", payload=payload)
    check("fuel: 주변 검색 POST 본문·경로 그대로 전달", status == 200 and RECORDER.last() == {
        "path": path, "method": "POST", "body": payload.decode(), "content_type": "application/json",
    } and response_headers.get("access-control-allow-origin") == [FUEL_ORIGIN])

    before = RECORDER.count()
    for method, target, body, expected in [
        ("GET", path + "?latitude=37.543219&longitude=127.012349", None, 405),
        ("HEAD", path, None, 405), ("POST", path + "?limit=1", payload, 400),
        ("POST", path, b"x" * 1025, 413), ("POST", "/v1/transport/fuel/stations", payload, 405),
    ]:
        status, _, _ = request(gw.port, target, headers, method, payload=body)
        check(f"fuel: 주변 검색 제한 {method} {expected} upstream 미호출",
              status == expected and RECORDER.count() == before, status)
    preflight = [("Origin", FUEL_ORIGIN), ("Access-Control-Request-Method", "POST")]
    status, cors, _ = request(gw.port, path, preflight, "OPTIONS")
    check("fuel: 주변 검색 POST preflight", status == 204 and cors.get("access-control-allow-methods") == ["POST, OPTIONS"]
          and RECORDER.count() == before)
    status, _, _ = request(gw.port, "/v1/transport/fuel/stations", preflight, "OPTIONS")
    check("fuel: 다른 읽기 POST preflight 거절", status == 403 and RECORDER.count() == before)

    SLOW_POST.set()
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(request, gw.port, path, headers, "POST", addr, payload)
                for addr in (BFF_ADDR, DIRECT_ADDR, BFF_ADDR)]
        replies = [job.result() for job in jobs]
    SLOW_POST.clear()
    check("fuel: 주변 검색 BFF·직접 합계 2건 실행, 1건 거절",
          sorted(status for status, _, _ in replies) == [200, 200, 429] and RECORDER.count() == before + 2)
    for status, busy, body in replies:
        if status == 429:
            check("fuel: 주변 검색 429 재조회 시각·CORS·problem", busy.get("retry-after") == ["2"]
                  and busy.get("access-control-allow-origin") == [FUEL_ORIGIN]
                  and busy.get("content-type") == ["application/problem+json"] and problem_of(body).get("instance") == path)
    stdout, stderr = gw.logs()
    check("fuel: 주변 좌표가 gateway 로그에 없음", all(value not in stdout + stderr
          for value in ("37.543219", "127.012349")))


def check_sessions(gw: Gateway) -> None:
    app = gw.name
    port = gw.port
    cookie = credentials(app, BFF_ADDR)
    android = credentials("fuel", DIRECT_ADDR)
    paths = (["stations", "stations/1/price-history", "statistics", "statistics/history",
              "places", "price-distribution", "area-catalog", "region-boundary"] if app == "fuel" else
             ["stations", "stations/AB-_09", "search?q=probe", "map?min_lon=126&max_lon=127&min_lat=37&max_lat=38&zoom=7"])
    data = [f"/v1/transport/{app}/{p}" for p in paths]
    before = RECORDER.count()
    for path in data:
        for method in ("GET", "HEAD"):
            status, headers, _ = request(port, path, method=method, login=False)
            check(f"{app}: 로그인 전 {method} {path} 차단", status == 401 and
                  "no-store" in headers.get("cache-control", [""])[0] and "set-cookie" not in headers, status)
    if app == "fuel":
        status, _, _ = request(port, "/v1/transport/fuel/nearby", method="POST", payload=b"{}", login=False)
        check("fuel: 비로그인 주변 검색 차단", status == 401, status)
    path = data[0]
    invalid = [
        ([credentials("fuel" if app == "ev" else "ev", BFF_ADDR)], BFF_ADDR),
        ([cookie, android], BFF_ADDR), ([cookie, cookie], BFF_ADDR),
        ([cookie, ("Origin", "https://other.invalid")], BFF_ADDR),
        ([cookie, ("X-Forwarded-For", BFF_ADDR)], DIRECT_ADDR),
        ([("Cookie", cookie[1] + "; extra=probe")], BFF_ADDR),
        ([("Cookie", f"__Host-kt-{app}=expired")], BFF_ADDR),
        ([("Authorization", "Bearer expired")], DIRECT_ADDR),
    ]
    if app == "ev":
        invalid.append(([android], DIRECT_ADDR))
    for i, (sent, source) in enumerate(invalid):
        status, headers, _ = request(port, path, sent, source=source, login=False)
        check(f"{app}: 잘못된 세션 또는 경계 {i} 거부", status == 401 and "set-cookie" not in headers, status)
    for value in ("outage", "redirect", "wrong", "created", "partial"):
        status, headers, _ = request(port, path, [("Cookie", f"__Host-kt-{app}={value}")], login=False)
        check(f"{app}: 확인 결과 {value} 거부", 500 <= status < 600 and "set-cookie" not in headers, status)
    for url in ("/_map_check", f"/map-auth/{app}/check"):
        check(f"{app}: 내부 확인 경로 {url} 직접 호출 차단", request(port, url, login=False)[0] == 404)
    check(f"{app}: 인증 거부·장애 시 데이터 조회 0건", RECORDER.count() == before)
    checks = CHECKS.count()
    for url in ("/health", "/readyz"):
        check(f"{app}: 비로그인 상태 경로 {url}", request(port, url, login=False)[0] == 200)
    options = [("Origin", f"https://{app}.digitie.mywire.org"), ("Access-Control-Request-Method", "GET")]
    check(f"{app}: 사전 요청과 상태 확인은 독립", request(port, path, options, "OPTIONS", login=False)[0] == 204
          and CHECKS.count() == checks)
    for url in data:
        for source in ((BFF_ADDR, DIRECT_ADDR) if app == "fuel" else (BFF_ADDR,)):
            before = RECORDER.count()
            status, headers, _ = request(port, url, [("X-Service-Token", "probe"), ("Proxy-Authorization", "probe"),
                                          ("X-Transport-Read-Proof", "forged"), ("X-Transport-Map-Client", "other"),
                                          ("X-KTT-API-Key", "external")], source=source)
            check(f"{app}: 인증 후 {source} {url} 조회, 쿠키 미노출", status == 200
                  and RECORDER.count() == before + 1 and RECORDER.last()["map_client"] == [app]
                  and "set-cookie" not in headers and headers.get("cache-control") == ["private, no-store"], status)
    for source in ((BFF_ADDR, DIRECT_ADDR) if app == "fuel" else (BFF_ADDR,)):
        previous = CHECKS.count()
        before = RECORDER.count()
        active = request(port, path, source=source)[0]
        REVOKED.set()
        try:
            revoked = request(port, path, source=source)[0]
        finally:
            REVOKED.clear()
        check(f"{app}: {source} 동일 세션 폐기 직후 차단",
              (active, revoked) == (200, 401) and CHECKS.count() == previous + 2
              and RECORDER.count() == before + 1)
    check(f"{app}: 확인 경로·헤더·본문 격리", all(r["valid"] for r in CHECKS.requests))
    logs = "".join(gw.logs())
    check(f"{app}: 자격 정보와 임의 경로를 로그에 남기지 않음",
          all(v not in logs for v in (cookie[1], map_proof(app), "probe-android", "extra=probe", "map-auth/", "q=probe")))


def check_my_car(gw: Gateway) -> None:
    """앱의 내 차와 현대자동차 콜백. 지도 로그인 확인을 거치지 않고 backend가 세션을 본다."""
    base, car = "/v1/my-car/fuel-android", "/cars/00000000-0000-4000-8000-000000000001"
    bearer = ("Authorization", "Bearer probe-android")
    checks = CHECKS.count()
    for method, path, payload in (("GET", "", None), ("DELETE", "", None), ("POST", "/connect", b"{}"),
                                  ("POST", "/finish", b'{"code":"x"}'), ("POST", "/refresh", b"{}"),
                                  ("PATCH", car, b'{"fuel":"B027"}')):
        status, headers, _ = request(gw.port, base + path, [bearer, ("X-Forwarded-For", "198.51.100.1")], method,
                                     DIRECT_ADDR, payload, login=False)
        seen = RECORDER.last()
        check(f"fuel: 내 차 {method} {path or '/'} 전달", status == 200 and "set-cookie" not in headers
              and (seen["method"], seen["path"], seen["body"]) == (method, base + path, (payload or b"").decode())
              and seen["bearer"] == [bearer[1]] and "x-transport-read-proof" not in seen["headers"], status)
    status, _, _ = request(gw.port, "/v1/my-car/callback?state=probe-state&code=probe-code",
                           [bearer, ("Cookie", "a=b")], login=False)
    check("fuel: 내 차 콜백은 자격 없이 질의만 전달", status == 200 and RECORDER.last()["bearer"] == []
          and "cookie" not in RECORDER.last()["headers"]
          and RECORDER.last()["path"] == "/v1/my-car/callback?state=probe-state&code=probe-code", status)
    check("fuel: 내 차는 지도 로그인 확인을 부르지 않음", CHECKS.count() == checks)
    before = RECORDER.count()
    for method, path, extra, expected in (
            ("PUT", base, [], 405), ("DELETE", base + "/connect", [], 405), ("GET", base + "/connect", [], 405),
            ("POST", "/v1/my-car/callback", [], 405), ("GET", "/v1/my-car/fuel", [], 404), ("GET", "/v1/my-car/ev", [], 404),
            ("GET", base + "?x=1", [], 400), ("GET", base, [("Cookie", "a=b")], 403), ("GET", base, [("Origin", FUEL_ORIGIN)], 403)):
        status, _, _ = request(gw.port, path, [bearer, *extra], method, DIRECT_ADDR, login=False)
        # 웹의 주소는 열린 곳이 없어 지도 로그인 확인이나 404에서 끝난다.
        check(f"fuel: 내 차 {method} {path} {expected}", status == expected or (expected == 404 and status == 401), status)
    # 현대자동차의 알림 주소. 받는 기능을 만들 때까지 본문을 넘기지 않고 거절한다.
    status, _, _ = request(gw.port, "/v1/my-car/events", [], "POST", DIRECT_ADDR, b'{"userId":"probe-event"}', login=False)
    check("fuel: 내 차 알림 주소의 POST 405", status == 405, status)
    check("fuel: 막은 내 차 요청은 upstream 미호출", RECORDER.count() == before)
    check("fuel: 내 차 경로와 인증 값을 로그에 남기지 않음",
          all(value not in "".join(gw.logs()) for value in ("probe-state", "probe-code", "probe-event", "my-car")))


def probe_fuel(gw: Gateway) -> None:
    check_render(gw)
    check_my_car(gw)
    print(f"INFO fuel: 기동 직후 memory {gw.memory_now()}", flush=True)
    places = "/v1/transport/fuel/places"
    check_limit_cap(gw, places, extra={"path": "/v1/transport/features/places", "kind": "fuel_station"})
    check_listener(gw, [places, "/v1/transport/fuel/stations", "/v1/transport/fuel/statistics", HISTORY])
    check_server_timing(gw, hidden=["/health", "/readyz", places, "/v1/transport/fuel/stations", HISTORY], kept=[])

    check_nearby(gw)

    # 장기 유가 추이: preflight·HEAD·CORS·큰 본문·두 몫. places 몫과 서로 막지 않는다.
    origin_history = [("Origin", FUEL_ORIGIN)]
    status, headers, _, seen = upstream_after(gw.port, HISTORY + "?scope=sido&scope_key=11", origin_history)
    exposed = [name.strip().lower() for name in (headers.get("access-control-expose-headers") or [""])[0].split(",")]
    check("fuel: 추이 200 + CORS origin·Expose(ETag) 한 줄, path·query 그대로",
          status == 200 and headers.get("access-control-allow-origin") == [FUEL_ORIGIN] and "etag" in exposed
          and len(headers.get("access-control-expose-headers") or []) == 1 and seen is not None
          and seen["path"] == HISTORY and seen["query"] == "scope=sido&scope_key=11", (status, headers, seen))
    before = RECORDER.count()
    status, headers, _ = request(gw.port, HISTORY, [("Origin", FUEL_ORIGIN), ("Access-Control-Request-Method", "GET")],
                                 method="OPTIONS")
    check("fuel: 추이 preflight 204(upstream 미호출)", status == 204 and RECORDER.count() == before
          and headers.get("access-control-allow-origin") == [FUEL_ORIGIN], (status, headers))
    status, _, _ = request(gw.port, HISTORY, [("Origin", "https://evil.example"),
                                              ("Access-Control-Request-Method", "GET")], method="OPTIONS")
    check("fuel: 추이 다른 origin preflight 403", status == 403, status)
    before = RECORDER.count()
    status, headers, _ = request(gw.port, HISTORY + "?scope=nationwide", method="HEAD")
    check("fuel: 추이 HEAD 200 — upstream은 GET reader를 받는다(proxy_method GET, stub은 do_GET만 있다)",
          status == 200 and RECORDER.count() == before + 1 and RECORDER.last()["path"] == HISTORY
          and headers.get("content-type") == ["application/json"], (status, headers))
    status, headers, body = request(gw.port, HISTORY, [("Origin", FUEL_ORIGIN), ("Accept-Encoding", "gzip"),
                                                       ("If-None-Match", HISTORY_ETAG)])
    exposed = (headers.get("access-control-expose-headers") or [""])[0]
    check("fuel: 추이 If-None-Match 304는 gzip 요청에도 그대로 전달(ETag·CORS·Expose ETag, 본문 없음)",
          status == 304 and headers.get("etag") == [HISTORY_ETAG] and body == b""
          and headers.get("access-control-allow-origin") == [FUEL_ORIGIN] and "ETag" in exposed, (status, headers))
    check_history_body(gw, ("identity", "gzip"))
    # BFF(127.0.0.1)와 직접 호출(127.0.0.2)을 섞어도 합계 한 상한이다(공개 BFF도 누구나 부를 수 있다).
    check_history_cap(gw, "BFF·직접 호출 합계", FUEL_HISTORY_CONN_LIMIT, (BFF_ADDR, DIRECT_ADDR), cors=True)
    status, headers, body = request(gw.port, f"{HISTORY}?status=429", origin_history)
    check("fuel: backend 추이 429는 바꾸지 않고 전달(Retry-After 7, stub 본문, CORS)",
          status == 429 and headers.get("retry-after") == ["7"] and b'"stub": true' in body
          and headers.get("access-control-allow-origin") == [FUEL_ORIGIN], (status, headers))
    with ThreadPoolExecutor(max_workers=FUEL_HISTORY_CONN_LIMIT) as pool:
        holders = [pool.submit(request, gw.port, f"{HISTORY}?slow=1", None, "GET", DIRECT_ADDR)
                   for _ in range(FUEL_HISTORY_CONN_LIMIT)]
        time.sleep(1.0)
        check("fuel: 직접 호출이 추이 상한을 채운 동안 BFF 추이도 429(합계 한 상한)", request(gw.port, HISTORY)[0] == 429)
        check("fuel: 추이 상한이 찬 동안 BFF places 200", request(gw.port, places)[0] == 200)
        check("fuel: 추이 상한이 찬 동안 직접 호출 places 200", request(gw.port, places, source=DIRECT_ADDR)[0] == 200)
        check("fuel: 추이 상한이 찬 동안 statistics 200", request(gw.port, "/v1/transport/fuel/statistics")[0] == 200)
        held = [future.result()[0] for future in holders]
    check("fuel: 추이 상한을 채운 연결 모두 200", held == [200] * len(held), held)

    # 읽지 않는 직접 호출: 본문(3MB, gzip으로도 거의 줄지 않음)이 gateway 버퍼와 송신 socket 버퍼보다 커서 자리를 쥔다.
    # send_timeout(10초) 뒤 끊겨 자리가 풀리고, 그동안 64MiB 안이다(실제 추이 본문은 0.46MB 이하라 보통은 곧바로 풀린다).
    stalled = []
    for _ in range(FUEL_HISTORY_CONN_LIMIT):
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sock.bind((DIRECT_ADDR, 0))
        sock.connect(("127.0.0.1", gw.port))
        sock.sendall(f"GET {HISTORY}?big=3000000 HTTP/1.1\r\nHost: probe\r\nAuthorization: Bearer probe-android\r\nAccept-Encoding: gzip\r\n\r\n".encode())
        stalled.append(sock)
    stalled_at = time.time()
    time.sleep(1.5)
    check(f"fuel: 읽지 않는 추이 {FUEL_HISTORY_CONN_LIMIT}건이 상한을 채움 → 다음 추이 429", request(gw.port, HISTORY)[0] == 429)
    check("fuel: 읽지 않는 추이 연결이 있어도 places 200", request(gw.port, places)[0] == 200)
    print(f"INFO fuel: 읽지 않는 추이 {FUEL_HISTORY_CONN_LIMIT}건 동안 memory {gw.memory_now()}", flush=True)
    freed = None
    while time.time() - stalled_at < 25:
        if request(gw.port, HISTORY)[0] == 200:
            freed = time.time() - stalled_at
            break
        time.sleep(0.5)
    check("fuel: 읽지 않는 추이 연결은 send_timeout(10초) 뒤 끊겨 자리가 풀림(8~16초)", freed is not None and 8 <= freed <= 16, freed)
    for sock in stalled:
        sock.close()

    # 실제 크기 본문(0.47MB)을 읽지 않는 연결 여럿: 자리는 본문을 커널에 넘기면 풀리므로 상한이 연결 수를 묶지 않는다(부분 완화).
    # 남은 본문이 커널 송신 버퍼에 있어도 64MiB 안인지 잰다.
    many = []
    for index in range(32):
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sock.bind((DIRECT_ADDR if index % 2 else BFF_ADDR, 0))
        sock.connect(("127.0.0.1", gw.port))
        encoding = "gzip" if index % 2 else "identity"
        sock.sendall(f"GET {HISTORY}?big={HISTORY_BODY} HTTP/1.1\r\nHost: probe\r\nAuthorization: Bearer probe-android\r\nAccept-Encoding: {encoding}\r\n\r\n".encode())
        many.append(sock)
        time.sleep(0.05)
    time.sleep(2.0)
    print(f"INFO fuel: 읽지 않는 실제 크기 추이 연결 32건 동안 memory {gw.memory_now()}", flush=True)
    _, oom, _ = gw.memory()
    check("fuel: 읽지 않는 실제 크기 추이 연결 32건에도 OOM 없음, places 200", not oom and request(gw.port, places)[0] == 200)
    for sock in many:
        sock.close()
    check_history_log(gw, 3)

    origin = [("Origin", FUEL_ORIGIN)]
    status, headers, _ = request(gw.port, places + "?limit=5000", origin)
    check("fuel: places 200 + CORS 허용 origin 유지",
          status == 200 and headers.get("access-control-allow-origin") == [FUEL_ORIGIN], (status, headers))
    exposed = [name.strip().lower() for name in (headers.get("access-control-expose-headers") or [""])[0].split(",")]
    check("fuel: places 200 X-Limit-Applied=900 + CORS Expose-Headers에 x-limit-applied(다른 출처 화면이 읽음)",
          status == 200 and headers.get("x-limit-applied") == ["900"] and "x-limit-applied" in exposed
          and len(headers.get("access-control-expose-headers") or []) == 1, headers)
    status, headers, _ = request(gw.port, places + "?limit=5000", origin, method="HEAD")
    check("fuel: places HEAD도 X-Limit-Applied=900(proxy_method GET)",
          status == 200 and headers.get("x-limit-applied") == ["900"], (status, headers))

    # 공개 UI 300곳(실측 약 0.40MB)과 상한 900곳(약 1.18MB) 크기 본문. 임시 파일 없이 전부 받아야 한다.
    for size in (420_000, 1_250_000):
        for encoding in ("identity", "gzip"):
            status, headers, body = request(gw.port, f"{places}?limit=300&big={size}",
                                            [("Accept-Encoding", encoding)])
            if encoding == "gzip":
                ok = status == 200 and headers.get("content-encoding") == ["gzip"]
                body = gzip.decompress(body) if ok else body
            else:
                ok = status == 200 and "content-encoding" not in headers
            check(f"fuel: places {size} bytes 본문({encoding}) 전체 수신", ok and len(body) >= size - 64,
                  (status, headers.get("content-encoding"), len(body)))

    status, headers, body = request(gw.port, f"{places}?status=429", origin)
    check("fuel: backend 429는 gateway가 바꾸지 않고 전달(Retry-After 7, stub 본문)",
          status == 429 and headers.get("retry-after") == ["7"] and b'"stub": true' in body, (status, headers))

    def busy_ok(label: str, headers: dict, body: bytes) -> None:
        problem = problem_of(body)
        check(f"fuel: {label} 429는 Retry-After 2 + problem+json 여섯 항목 + CORS",
              headers.get("retry-after") == ["2"]
              and headers.get("content-type", [""])[0].startswith("application/problem+json")
              and set(problem) == {"type", "title", "status", "detail", "instance", "code"}
              and problem.get("status") == 429 and problem["code"] == "RATE_LIMITED" and problem.get("instance") == places
              and headers.get("access-control-allow-origin") == [FUEL_ORIGIN]
              and "Retry-After" in (headers.get("access-control-expose-headers") or [""])[0]
              and "x-limit-applied" not in headers,
              (headers, body[:300]))

    for label, source, limit in (("BFF(127.0.0.1)", BFF_ADDR, FUEL_BFF_CONN_LIMIT),
                                 ("직접 호출(127.0.0.2)", DIRECT_ADDR, FUEL_DIRECT_CONN_LIMIT)):
        results = concurrent(gw.port, f"{places}?slow=1", limit + 1, origin, source)
        statuses = sorted(status for status, _, _ in results)
        check(f"fuel: {label} 동시 {limit + 1}건 → 200 {limit}건·429 1건", statuses == [200] * limit + [429], statuses)
        for status, headers, body in results:
            if status == 429:
                busy_ok(f"{label} 상한", headers, body)

    # 읽지 않는(멈춘) 직접 호출이 자기 몫을 다 써도 BFF·다른 경로는 막히지 않고, send_timeout(10초) 뒤 자리가 풀린다.
    # 본문(3MB, gzip으로도 거의 줄지 않음)은 gateway 버퍼(512KiB)와 송신 socket 버퍼(sndbuf 256k, 실제 약 512KiB)보다 커서
    # 쓰기가 실제로 멈춘다. 나머지는 upstream socket 수신 버퍼에 남는다(실제 places 본문은 1.2MB 이하라 이보다 작다).
    stalled = []
    for _ in range(FUEL_DIRECT_CONN_LIMIT):
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sock.bind((DIRECT_ADDR, 0))
        sock.connect(("127.0.0.1", gw.port))
        sock.sendall(f"GET {places}?limit=900&big=3000000 HTTP/1.1\r\nHost: probe\r\nAuthorization: Bearer probe-android\r\n"
                     "Accept-Encoding: gzip\r\n\r\n".encode())
        stalled.append(sock)
    stalled_at = time.time()
    time.sleep(1.5)
    status, _, _ = request(gw.port, places, origin, source=DIRECT_ADDR)
    check(f"fuel: 멈춘 직접 호출 {FUEL_DIRECT_CONN_LIMIT}건이 몫을 채움 → 다음 직접 호출 429", status == 429, status)
    status, headers, _ = request(gw.port, places, origin, source=BFF_ADDR)
    check("fuel: 직접 호출 몫이 찬 동안 BFF places 200(CORS 포함)",
          status == 200 and headers.get("access-control-allow-origin") == [FUEL_ORIGIN], (status, headers))
    with ThreadPoolExecutor(max_workers=FUEL_BFF_CONN_LIMIT) as pool:
        holders = [pool.submit(request, gw.port, f"{places}?slow=1&big=420000", [("Accept-Encoding", "identity")])
                   for _ in range(FUEL_BFF_CONN_LIMIT)]
        time.sleep(1.0)
        status, _, _ = request(gw.port, places)
        check(f"fuel: BFF 몫도 참 → {FUEL_BFF_CONN_LIMIT + 1}번째 BFF 429(두 몫 모두 가득)", status == 429, status)
        status, _, _ = request(gw.port, "/v1/transport/fuel/stations")
        check("fuel: places 두 몫이 모두 찬 동안에도 stations 200", status == 200, status)
        status, _, _ = request(gw.port, HISTORY)
        check("fuel: places 두 몫이 모두 찬 동안에도 추이 200(다른 zone)", status == 200, status)
        print(f"INFO fuel: 두 몫이 찬 동안 memory {gw.memory_now()}", flush=True)
        held = [future.result()[0] for future in holders]
        check(f"fuel: BFF 몫을 채운 {FUEL_BFF_CONN_LIMIT}건은 모두 200", held == [200] * FUEL_BFF_CONN_LIMIT, held)
    freed = None
    while time.time() - stalled_at < 25:
        if request(gw.port, places, source=DIRECT_ADDR)[0] == 200:
            freed = time.time() - stalled_at
            break
        time.sleep(0.5)
    check("fuel: 멈춘 직접 호출은 send_timeout(10초) 뒤 끊겨 몫이 풀림(8~16초)",
          freed is not None and 8 <= freed <= 16, freed)
    for sock in stalled:
        sock.close()

    _, stderr = gw.logs()
    check("fuel: 상한 거절을 오류 로그에 원문으로 쓰지 않는다", "/v1/transport/fuel/places" not in stderr)
    stdout, _ = gw.logs()
    rejected = [line for line in stdout.splitlines() if '"GET /v1/transport/fuel/places" 429 ' in line]
    gateway_busy = [line for line in rejected if " uct=- " in line]
    backend_busy = [line for line in rejected if " ust=429" in line]
    check("fuel: gateway 상한 429 줄은 uct=- ust=-", len(gateway_busy) >= 4
          and all(" ust=- " in line for line in gateway_busy), gateway_busy[:2])
    check("fuel: backend 429 전달 줄은 ust=429이고 uct 값이 있음",
          len(backend_busy) == 1 and " uct=- " not in backend_busy[0], backend_busy)
    check("fuel: 429 줄은 gateway 상한 또는 backend 전달 둘 중 하나",
          len(rejected) == len(gateway_busy) + len(backend_busy), rejected)

    check_access_log(gw, with_gz=True)
    check_no_temp_file(gw)
    peak, oom, workers = gw.memory()
    print(f"INFO fuel: memory.peak={peak} bytes ({(peak or 0) / 1048576:.1f}MiB), workers={workers}, "
          f"limit={FUEL_MEMORY}", flush=True)
    check(f"fuel: {FUEL_MEMORY} 한도에서 OOM 없음", not oom and peak is not None and peak < 64 * 1048576, (peak, oom))


def check_ev_compose() -> None:
    env = dict(os.environ, TRANSPORT_EV_RELEASE_SHA="a" * 40, TRANSPORT_EV_GATEWAY_IMAGE="probe:gateway",
               TRANSPORT_EV_WEB_IMAGE="probe:web", NEXT_PUBLIC_VWORLD_API_KEY="probe", TRANSPORT_EV_MAP_TOKEN="probe")
    for key in ("TRANSPORT_EV_API_PORT", "TRANSPORT_EV_WEB_PORT", "COMPOSE_PROJECT_NAME"):
        env.pop(key, None)
    result = run(["docker", "compose", "--env-file", os.devnull, "-f", str(ROOT / "docker-compose.ev.yml"),
                  "config", "--format", "json"], env=env)
    if result.returncode:
        raise SetupFailure("충전소 Compose 검사 실패")
    config = json.loads(result.stdout)
    services = config["services"]
    check("ev: 공개 두 역할만 분리", config["name"] == "kor-travel-transport-ev"
          and set(services) == {"ev-api-gateway", "ev-web"})
    expected = {
        "ev-api-gateway": {"TRANSPORT_EV_API_PORT": "12309", "TRANSPORT_EV_MAP_TOKEN": "probe"},
        "ev-web": {"TRANSPORT_UI_MODE": "ev", "TRANSPORT_UI_PUBLIC_ORIGIN": "https://ev.digitie.mywire.org",
                   "TRANSPORT_EV_WEB_PORT": "12310", "BACKEND_INTERNAL_URL": "http://127.0.0.1:12309"},
    }
    for name, values in expected.items():
        service = services[name]
        check(f"ev: {name} 실행 환경과 격리", service["environment"] == values
              and service["network_mode"] == "host" and not any(service.get(k) for k in
              ("volumes", "secrets", "configs", "privileged", "env_file")))


def probe_ev(gw: Gateway) -> None:
    check_render(gw)
    config = run(["docker", "exec", gw.container, "cat", "/etc/nginx/nginx.conf"])
    check("ev: 호스트 크기와 무관하게 worker 4개", "worker_processes 4;" in config.stdout.splitlines())
    port = gw.port
    base = "/v1/transport/ev/stations"
    detail = base + "/AB-_09"
    origin = "https://ev.digitie.mywire.org"
    gen = "a" * 64
    query = ("q=%EC%84%9C%EC%9A%B8+probe-ev&limit=1000&offset=10000000&generation=" + gen
             + "&min_lon=126.912345&max_lat=38&min_lat=37&max_lon=127")
    box = "min_lon=126.912345&min_lat=37&max_lon=127.5&max_lat=38"
    old_box = "min_longitude=126.912345&min_latitude=37&max_longitude=127.5&max_latitude=38"
    area = "/v1/transport/ev/map?" + box + "&zoom="
    find = "/v1/transport/ev/search?q="
    headers = [("Origin", origin),
               ("X-Transport-Admin-Token", "probe"), ("X-Kor-Travel-Transport-Admin-Proxy-Secret", "probe"), ("X-Transport-Listener", "internal"),
               ("X-Forwarded-For", "127.0.0.1"), ("X-Service-Token", "probe")]
    for path in (base, base + "?limit=010&offset=00", base + "?" + query, detail + "?generation=" + gen, base + "/" + "x" * 64,
                 area + "4", area + "20&speed=slow%2Crapid&center_lon=127&center_lat=37.2",
                 base + "?" + old_box, "/v1/transport/ev/map?" + old_box + "&zoom=20&center_longitude=127&center_latitude=37.2",
                 find + "%EC%84%9C%EC%9A%B8+probe-ev", find + "ab&speed=fast"):
        status, h, body, seen = upstream_after(port, path, headers)
        check("ev: 원문 조회와 응답 본문 보존", status == 200 and seen and json.loads(body) == {"stub": True, **seen}
              and seen["path"] == path.partition("?")[0] and seen["query"] == path.partition("?")[2])
        check("ev: 공개 읽기만 전달", seen and seen["method"] == "GET" and seen["listener"] == ["public"]
              and seen["map_client"] == ["ev"]
              and [key for key in seen["headers"] if key != "connection"] == [
                  "host", "x-transport-listener", "x-transport-map-client", "x-transport-read-proof",
              ], seen and seen["headers"])
        if path == base and seen:
            print("INFO ev: upstream header names", seen["headers"])
        check("ev: 공개 출처 하나만 허용", h.get("access-control-allow-origin") == [origin]
              and not {"set-cookie", "access-control-allow-credentials", "server-timing"} & h.keys())
    status, h, body = request(port, detail, [("Origin", origin + ".invalid")], "HEAD")
    check("ev: 타 출처 HEAD 거부와 본문·CORS 없음", status == 401 and not body and "access-control-allow-origin" not in h)
    status, h, _ = request(port, base + "/backend-busy")
    check("ev: 장애 상태 보존", status == 503 and h.get("retry-after") == ["60"])
    before = RECORDER.count()
    for path in ("/health", "/readyz", base, detail):
        for method, source, expected in (("GET", origin, 204), ("HEAD", origin, 204),
                                         ("POST", origin, 403), ("GET", "null", 403)):
            status, h, _ = request(port, path, [("Origin", source), ("Access-Control-Request-Method", method)],
                                   "OPTIONS")
            check(f"ev: 사전 요청 {method} {expected}", status == expected and
                  (expected != 204 or h.get("access-control-allow-origin") == [origin]))
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        check(f"ev: {method} 거부", request(port, base, method=method)[0] == 405)
    for path in ("/v1/service/exports/ev-stations", "/v1/admin", "/metrics", "/docs", "/openapi.json",
                 "/v1/transport/mobility/ev", "/v1/transport/fuel/places", "/v1/transport/ev/map/", "/v1/transport/ev/search/x", base + "/", base + "/a%2Fb",
                 base + "/../stations", base + "//abc", base + "/" + "x" * 65, detail + "/more"):
        check(f"ev: 경로 차단 {path}", request(port, path, headers)[0] == 404)
    for path in (detail + "?q=x", detail + "?generation=bad", base + "?limit=0", base + "?limit=1001",
                 base + "?limit=1&q=x&limit=2", base + "?%6cimit=2", base + "?offset=10000001",
                 base + "?q=%00", base + "?min_longitude=127", base + "?min_lon=127", base + "?admin=1", base + "?generation=" + "A" * 64,
                 "/v1/transport/ev/map", "/v1/transport/ev/map?zoom=7", area + "3", area + "21", area + "7&speed=all",
                 area + "7&zoom=8", area + "7&q=x", area + "7&speed=slow,slow,slow,slow", "/v1/transport/ev/search",
                 find, find + "%00a", find + "ab&zoom=7", find + "ab&speed="):
        check(f"ev: 잘못된 질의 차단 {path}", request(port, path)[0] == 422)
    for path in (base + "?" + box + "&" + old_box, base + "?" + old_box + "&" + box, area + "7&center_longitude=127&center_latitude=37",
                 "/v1/transport/ev/map?min_lon=126&min_latitude=37&max_lon=127&max_latitude=38&zoom=7"):
        check(f"ev: 섞인 이름 차단 {path}", request(port, path)[0] == 400)
    check("ev: 차단·사전 요청이 backend에 닿지 않음", RECORDER.count() == before)
    # 직접 호출은 거부하고 BFF는 허용한다. 두 경우 모두 검색어·지도 범위·상세 ID를 남기지 않는다.
    for source in (BFF_ADDR, DIRECT_ADDR):
        for target, expected in ((base + "?" + query, 200), (detail, 200),
                                 (area + "7", 200), (find + "probe-ev", 200),
                                 (base + "?q=probe-ev&limit=0", 422), (base + "/backend-busy", 503)):
            if source == DIRECT_ADDR and expected != 422:
                expected = 401
            check(f"ev: 합성 접근 {source} {expected}", request(port, target, source=source)[0] == expected)
    stdout, stderr = gw.logs()
    check("ev: 정상·오류 접근 기록 확인", all(f"GET {entry} " in stdout for entry in
          ("list 200", "detail 200", "map 200", "search 200", "list 422", "detail 503")))
    check("ev: 로그에 검색어·좌표·상세 ID 없음", not any(value in stdout + stderr for value in
          ("probe-ev", "%EC%84%9C", "서울", "126.912345", "AB-_09", "backend-busy")))


def check_map_web(gw: Gateway) -> None:
    """빌드한 Next 중계 → 실제 gateway → 합성 인증·데이터. 외부 로그인 주소는 호출하지 않는다."""
    frontend = ROOT / "packages/kor-travel-transport-admin/frontend"
    if not (frontend / ".next/standalone/server.js").is_file():
        raise SetupFailure("관리 frontend의 npm run build가 먼저 필요합니다.")
    app = gw.name
    if gw.port != {"ev": 12309, "fuel": 12307}[app]:
        raise SetupFailure("지도 웹은 고정 loopback 포트만 사용합니다.")
    with socket.socket() as sock:
        sock.bind((BFF_ADDR, 0))
        port = sock.getsockname()[1]
    env = {
        "PATH": os.environ["PATH"], "NEXT_TELEMETRY_DISABLED": "1",
        "TRANSPORT_UI_MODE": app, "TRANSPORT_UI_PUBLIC_ORIGIN": f"http://{BFF_ADDR}:{port}",
        "BACKEND_INTERNAL_URL": f"http://{BFF_ADDR}:{gw.port}",
    }
    path = f"/api/public/{app}/stations"
    cmd = ["node", str(ROOT / "scripts/start-standalone-web.mjs"), "--hostname", BFF_ADDR, "--port", str(port)]
    with subprocess.Popen(cmd, cwd=frontend, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as web:
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and web.poll() is None:
                try:
                    status = request(port, path)[0]
                    break
                except OSError:
                    time.sleep(0.2)
            else:
                raise SetupFailure(f"{app}: 격리 웹 기동 실패")
            check(f"{app}: 웹 비로그인 거절", status == 401)
            forged = [("X-Transport-Read-Proof", "forged"), ("X-Transport-Map-Client", app),
                      ("Authorization", "Bearer probe-android"), ("X-KTT-API-Key", "external")]
            before = RECORDER.count()
            check(f"{app}: 클라이언트가 제출한 증명은 로그인 대체 불가",
                  request(port, path, forged)[0] == 401 and RECORDER.count() == before)
            cookie = credentials(app, BFF_ADDR)
            sent = [cookie, *forged]
            previous = CHECKS.count()
            status, headers, body = request(port, path, sent)
            check(f"{app}: 웹 세션을 확인한 뒤에만 지도별 증명 전달",
                  status == 200 and CHECKS.count() == previous + 1 and RECORDER.count() == before + 1
                  and RECORDER.last()["map_client"] == [app] and "set-cookie" not in headers
                  and "no-store" in headers.get("cache-control", [""])[0]
                  and map_proof(app).encode() not in body and cookie[1].encode() not in body, status)
            REVOKED.set()
            status = request(port, path, sent)[0]
            check(f"{app}: 동일 쿠키 폐기 직후 웹 재조회 차단",
                  status == 401 and CHECKS.count() == previous + 2 and RECORDER.count() == before + 1, status)
        finally:
            REVOKED.clear()
            web.terminate()
            try:
                web.wait(timeout=8)
            except subprocess.TimeoutExpired:
                web.kill()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--admin-port", type=int, default=12301)
    parser.add_argument("--fuel-port", type=int, default=12307)
    parser.add_argument("--ev-port", type=int, default=12309)
    parser.add_argument("--keep", action="store_true", help="끝난 뒤 컨테이너를 지우지 않는다(디버그)")
    parser.add_argument("--with-map-web", action="store_true", help="미리 빌드한 Next 중계와 세션 폐기까지 확인")
    args = parser.parse_args()

    started = time.time()
    fuel_tag = f"gateway-probe-fuel:{uuid.uuid4().hex[:12]}"
    ev_tag = f"gateway-probe-ev:{uuid.uuid4().hex[:12]}"
    stub = auth = None
    gateways: list[Gateway] = []
    try:
        for port in (UPSTREAM_PORT, args.admin_port, args.fuel_port, args.ev_port):
            if not port_free(port):
                raise SetupFailure(f"port {port} 사용 중: 비어 있는 환경(CI runner 등)에서 실행한다")
        admin_image, fuel_base = compose_image(), dockerfile_image()
        check(f"compose 12301 gateway·fuel Dockerfile이 probe 고정 이미지와 같은 tag@digest({NGINX_IMAGE})",
              admin_image == NGINX_IMAGE and fuel_base == NGINX_IMAGE, (admin_image, fuel_base))
        check_ev_compose()
        check("ev: 고정 nginx 이미지 일치", dockerfile_image(EV_DOCKERFILE) == NGINX_IMAGE)
        if FAILURES:
            return 1
        pull(NGINX_IMAGE)

        # 공개 이미지마다 운영 Dockerfile과 해당 template만 빌드 문맥에 넣는다.
        for tag, template, dockerfile in ((fuel_tag, FUEL_TEMPLATE, FUEL_DOCKERFILE),
                                          (ev_tag, EV_TEMPLATE, EV_DOCKERFILE)):
            with tempfile.TemporaryDirectory() as context:
                target = Path(context) / template.relative_to(ROOT)
                target.parent.mkdir(parents=True)
                shutil.copy(template, target)
                built = run(["docker", "buildx", "build", "--network", "none", "--platform", "linux/amd64", "--load", "-q", "-t", tag, "-f", str(dockerfile), context])
                if built.returncode:
                    raise SetupFailure(f"{tag} gateway build: {built.stderr[-1500:]}")

        admin = Gateway("admin", NGINX_IMAGE, args.admin_port, "TRANSPORT_PUBLIC_API_PORT", ADMIN_TEMPLATE, [
            "-e", "TRANSPORT_EXPORT_CONSUMER_CIDR=127.0.0.1/32", "-e", "TRANSPORT_MCP_CONSUMER_CIDR=127.0.0.1/32",
            "-v", f"{ADMIN_TEMPLATE}:/etc/nginx/templates/default.conf.template:ro",
            "-v", f"{ADMIN_ALLOWLIST}:/docker-entrypoint.d/19-export-allowlist.sh:ro",
        ])
        # 운영(ODROID M1S, 4코어 → worker_processes auto = 4)과 같은 worker 수로 띄운다.
        cpuset = ["--cpuset-cpus", "0-3"] if (os.cpu_count() or 1) >= 4 else []
        fuel = Gateway("fuel", fuel_tag, args.fuel_port, "TRANSPORT_FUEL_API_PORT", FUEL_TEMPLATE,
                       ["--memory", FUEL_MEMORY, "--memory-swap", FUEL_MEMORY_SWAP, *cpuset])

        ev = Gateway("ev", ev_tag, args.ev_port, "TRANSPORT_EV_API_PORT", EV_TEMPLATE,
                     ["--memory", FUEL_MEMORY, "--memory-swap", FUEL_MEMORY_SWAP])
        stub = start_stub()
        auth = start_stub(0, SessionStub)
        for gw in (admin, fuel, ev):
            result = gw.nginx_t()
            check(f"{gw.name}: nginx -t ({gw.image})", result.returncode == 0 and "test is successful" in result.stderr,
                  result.stderr[-800:])
        if not FAILURES:
            for gw in (admin, fuel, ev):
                gateways.append(gw)
                gw.start(auth.server_port)
            probe_admin(admin)
            check_sessions(ev)
            check_sessions(fuel)
            probe_ev(ev)
            probe_fuel(fuel)
            if args.with_map_web:
                check_map_web(ev)
                check_map_web(fuel)
    except SetupFailure as error:
        print(f"SETUP FAIL {error}", flush=True)
        return 1
    finally:
        if auth is not None:
            auth.shutdown()
            auth.server_close()
        if stub is not None:
            stub.shutdown()
        if not args.keep:
            for gw in gateways:
                gw.stop()
            run(["docker", "image", "rm", fuel_tag, ev_tag])
    print(f"\n{'FAIL' if FAILURES else 'OK'}: {len(FAILURES)} failure(s), {time.time() - started:.1f}s", flush=True)
    for name in FAILURES:
        print("  - " + name)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
