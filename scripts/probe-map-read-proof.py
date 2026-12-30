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
}
server {
    listen 127.0.0.1:12999;
    location / {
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
    conf = STUB
    checks = []
    for n, service in enumerate(("ev", "fuel")):
        name = "TRANSPORT_" + service.upper()
        route = "/v1/transport/" + service + "/stations"
        template = (ROOT / f"deploy/transport-{service}/api-gateway.conf.template").read_text()
        for i, proof in enumerate(("", f"synthetic-{service}-read-" + "a" * 32)):
            port = 13200 + n * 10 + i
            rendered = template.replace("${" + name + "_API_PORT}", str(port)).replace(
                "${" + name + "_MAP_TOKEN}", proof,
            ).replace("${NGINX_LOCAL_RESOLVERS}", "127.0.0.1")
            target = f"https://${service}_auth_host/map-auth/{service}/check"
            assert rendered.count(target) == 1
            rendered = rendered.replace(target, "http://127.0.0.1:12999")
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
