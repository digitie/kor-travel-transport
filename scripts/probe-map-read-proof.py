# SPDX-License-Identifier: GPL-3.0-or-later
"""실제 nginx에서 로그인 확인 204만 내부 지도 증명으로 바뀌는지 검사한다. 외부 연결·이미지 받기 없음."""

import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STUB = """
server {
    listen 127.0.0.1:12302;
    location / { return 200 "$http_x_transport_map_client:$http_x_transport_read_proof"; }
}
server {
    listen 127.0.0.1:12303;
    location / { return $STATUS; }
}
"""


def main():
    image = (ROOT / "deploy/transport-ev/Dockerfile.gateway").read_text().split("FROM ")[1].split()[0]
    conf = STUB.replace("$STATUS", "204")
    checks = []
    for n, service in enumerate(("ev", "fuel")):
        name = "TRANSPORT_" + service.upper()
        route = "/v1/transport/" + service + "/stations"
        template = (ROOT / f"deploy/transport-{service}/api-gateway.conf.template").read_text()
        # 모의 서버는 고정 응답만 낸다. 실제 로그인 호스트와 무관한 전용 설정 사본에서 실행한다.
        for i, status in enumerate((None, 204, 200, 401)):
            port = 13200 + n * 10 + i
            proof = f"synthetic-{service}"
            rendered = template.replace("${" + name + "_API_PORT}", str(port)).replace(
                "${" + name + "_MAP_TOKEN}", proof,
            )
            if "proxy_pass https:" in rendered:
                raise RuntimeError("로그인 통합본은 gateway-probe의 격리 인증 stub으로 확인하세요.")
            if status:
                target = port + 100
                rendered = rendered.replace("server {", """server {
    auth_request /_check;
    location = /_check {
        internal;
        auth_request off;
        proxy_set_header Host local;
        proxy_pass http://127.0.0.1:PORT/;
    }""".replace("PORT", str(target)), 1)
                rendered += f"\nserver {{ listen 127.0.0.1:{target}; return {status}; }}\n"
            # map 이름과 limit_conn 영역은 서버 간에 공유하지 않는다.
            rendered = rendered.replace(service + "_", f"{service}{i}_")
            conf += rendered
            read = f"wget -qO- --header='X-Transport-Read-Proof: forged' http://127.0.0.1:{port}{route}"
            if status == 401:
                checks.append(f"if {read} >/dev/null; then exit 1; fi")
            else:
                expected = proof if status == 204 else ""
                checks.append(f'test "$({read})" = "{service}:{expected}"')
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "test.conf"
        path.write_text("events {}\nhttp {\n" + conf + "\n}\n")
        subprocess.run([
            "docker", "run", "--rm", "--pull=never", "--platform", "linux/amd64", "--network", "none",
            "--memory", "96m", "--memory-swap", "96m", "-v", f"{path}:/probe.conf:ro", "--entrypoint", "sh",
            image, "-ec", "nginx -t -c /probe.conf && nginx -c /probe.conf\n" + "\n".join(checks),
        ], check=True)
    print(f"{len(checks)} checks passed")


if __name__ == "__main__":
    main()
