# SPDX-License-Identifier: GPL-3.0-or-later
"""로그인 결과와 지도 증명의 조합을 실제 nginx에서 검사한다. 외부 접속·이미지 받기 없음."""

import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# 서비스 증명이 auth_request로 돌아가거나 사용자 자격이 데이터 쪽으로 넘어가면 거절한다.
STUB = """
server {
    listen 127.0.0.1:12302;
    location / {
        if ($http_cookie != "") { return 403; }
        if ($http_authorization != "") { return 403; }
        if ($http_x_ktt_api_key != "") { return 403; }
        return 200 "$http_x_transport_map_client:$http_x_transport_read_proof";
    }
    location = /auth/oauth/google/callback {
        access_log off;
        if ($http_authorization$http_cookie$http_x_transport_read_proof != "") { return 400; }
        return 200 "$request_method:$http_x_kt_login_callback:$args";
    }
    location /map-auth/fuel-android/ {
        if ($http_cookie$http_x_transport_read_proof$http_x_transport_map_client != "") { return 400; }
        if ($http_x_kt_login_callback$http_x_ktt_api_key != "") { return 400; }
        return 200 "$request_method:$uri:$http_authorization:$http_content_type:$content_length";
    }
    location ~ ^/map-auth/(fuel|ev)/check$ {
        if ($http_x_transport_read_proof != "") { return 400; }
        if ($http_x_transport_map_client != "") { return 400; }
        if ($http_cookie ~ "=valid") { return 204; }
        if ($http_cookie ~ "=wrong") { return 200; }
        if ($http_cookie ~ "=partial") { return 206; }
        return 401;
    }
}
"""


def main():
    image = (ROOT / "deploy/transport-ev/Dockerfile.gateway").read_text().split("FROM ")[1].split()[0]
    conf = STUB + (ROOT / "deploy/transport-admin/parking-callback.conf").read_text()
    checks = []
    callback = "/auth/oauth/google/callback?code=example&state=probe"

    def check_callback(base, service):
        forged = "fuel" if service != "fuel" else "ev"
        cmd = (f"wget -qO- --header='X-KT-Login-Callback: {forged}' --header='Cookie: ignored=yes' "
               f"--header='Authorization: ignored' --header='X-Transport-Read-Proof: forged' '{base}{callback}'")
        checks.append(f'test "$({cmd})" = "GET:{service}:code=example&state=probe"')
        checks.append(f"if wget -qO- --post-data=x '{base}{callback}' >/dev/null 2>&1; then exit 1; fi")

    parking = "http://127.0.0.1:12311"
    check_callback(parking, "parking")
    for path in ("/health", "/readyz", "/map-auth/parking/session", "/map-auth/parking/check",
                 "/v1/dashboard/bootstrap", "/v1/transport/providers", "/auth/oauth/google/callback/"):
        checks.append(f"if wget -qO- '{parking}{path}' >/dev/null 2>&1; then exit 1; fi")

    checks.append("printf '%08260d' 0 >/tmp/token-body; printf '%09217d' 0 >/tmp/oversize")
    for n, service in enumerate(("ev", "fuel")):
        name = "TRANSPORT_" + service.upper()
        route = "/v1/transport/" + service + "/stations"
        template = (ROOT / f"deploy/transport-{service}/api-gateway.conf.template").read_text()
        for i, proof in enumerate(("", f"synthetic-{service}-read-" + "a" * 32)):
            port = 13200 + n * 10 + i
            rendered = template.replace("${" + name + "_API_PORT}", str(port)).replace(
                "${" + name + "_MAP_TOKEN}", proof,
            )
            target = f"http://127.0.0.1:12302/map-auth/{service}/check"
            assert rendered.count(target) == 1
            base = f"http://127.0.0.1:{port}"
            check_callback(base, service)
            mobile = "/map-auth/fuel-android/"
            for action in ("native-start", "native-exchange"):
                url = base + mobile + action
                post = "wget -qO- --post-data='{}' --header='Content-Type: application/json'"
                if service == "fuel":
                    cmd = (f"{post} --header='X-KT-Login-Callback: forged' --header='X-KTT-API-Key: forged' "
                           f"--header='X-Transport-Read-Proof: forged' {url}")
                    checks.append(f'test "$({cmd})" = "POST:{mobile}{action}::application/json:2"')
                else:
                    checks.append(f"if {post} {url} >/dev/null 2>&1; then exit 1; fi")
                for request in (f"wget -qO- {url}", f"{post} {url}?x=1", f"{post} {url}/",
                                f"{post} --header='Cookie: invalid=yes' {url}",
                                f"{post} --header='Origin: https://invalid.example' {url}"):
                    checks.append(f"if {request} >/dev/null 2>&1; then exit 1; fi")
            if service == "fuel":
                large = "wget -qO- --header='Content-Type: application/json' --post-file=/tmp/token-body"
                cmd = f"{large} {base}{mobile}native-exchange"
                checks.append(f'test "$({cmd})" = "POST:{mobile}native-exchange::application/json:8260"')
                checks.append(f"if {large} {base}{mobile}native-start >/dev/null 2>&1; then exit 1; fi")
                checks.append(f"if wget -qO- --post-file=/tmp/oversize {base}{mobile}native-exchange "
                              ">/dev/null 2>&1; then exit 1; fi")
                for action in ("start", "exchange", "session", "logout"):
                    method = "GET" if action == "session" else "POST"
                    post = "" if method == "GET" else "--post-data='{}' --header='Content-Type: application/json'"
                    body = ":" if method == "GET" else "application/json:2"
                    cmd = (f"wget -qO- {post} --header='Authorization: Bearer probe' "
                           f"--header='X-Transport-Read-Proof: forged' {base}{mobile}{action}")
                    checks.append(f'test "$({cmd})" = "{method}:{mobile}{action}:Bearer probe:{body}"')
            blocked = ["/map-auth/ev/session", "/map-auth/fuel/check", mobile + "start", mobile + "check"]
            if service == "ev":
                blocked.append(mobile + "session")
            for path in blocked:
                checks.append(f"if wget -qO- '{base}{path}' >/dev/null 2>&1; then exit 1; fi")
            # 합친 시험 설정에서 변수·동시 처리 영역 이름을 서버별로 분리한다.
            conf += rendered.replace(service + "_", f"{service}{i}_")
            for cookie in ("valid", "wrong", "partial", "expired"):
                read = (f"wget -qO- --header='Cookie: __Host-kt-{service}={cookie}' "
                        "--header='X-Transport-Map-Client: forged' --header='X-Transport-Read-Proof: forged' "
                        f"--header='X-KTT-API-Key: forged' http://127.0.0.1:{port}{route}")
                if proof and cookie == "valid":
                    checks.append(f'test "$({read})" = "{service}:{proof}"')
                else:
                    checks.append(f"if {read} >/dev/null 2>&1; then exit 1; fi")
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "test.conf"
        path.write_text("events {}\nhttp {\nvariables_hash_bucket_size 128;\n" + conf + "\n}\n")
        subprocess.run([
            "docker", "run", "--rm", "--pull=never", "--platform", "linux/amd64", "--network", "none",
            "--memory", "96m", "--memory-swap", "96m", "-v", f"{path}:/probe.conf:ro", "--entrypoint", "sh",
            image, "-ec", "nginx -t -c /probe.conf && nginx -c /probe.conf\n" + "\n".join(checks),
        ], check=True)
    print(f"{len(checks)} checks passed")


if __name__ == "__main__":
    main()
