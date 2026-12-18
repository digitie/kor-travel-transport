"""provider 키 암호화 key(`TRANSPORT_CREDENTIAL_ENCRYPTION_KEY`)가 키를 읽는 모든 Python 서비스 컨테이너에 들어가는가.

운영 bringup은 `--env-file`로 compose 변수만 주고 서비스에 `env_file`이 없다 — compose `environment:`에 명시해야 컨테이너에
들어간다. 빠지면 그 프로세스는 저장된 키를 읽지 못해(env로 대신하지 않음) provider 호출이 비어 있는 키로 실패한다.
"""

from pathlib import Path

import yaml

KEY = "TRANSPORT_CREDENTIAL_ENCRYPTION_KEY"
PASSTHROUGH = "${TRANSPORT_CREDENTIAL_ENCRYPTION_KEY:-}"


def _root() -> Path:
    backend = Path(__file__).resolve().parents[1]
    contract = backend / "compose-contract"
    return contract if contract.is_dir() else backend.parent


def _services(filename: str) -> dict:
    # safe_load는 anchor·merge key(`<<: *…`)를 풀어 실제 environment를 돌려준다.
    return yaml.safe_load((_root() / filename).read_text(encoding="utf-8"))["services"]


def test_every_runtime_settings_process_receives_the_encryption_key() -> None:
    expected = {
        "docker-compose.shared.yml": ("backend", "dagster-code-server"),
        "docker-compose.yml": ("backend",),
        "docker-compose.live.yml": ("backend",),
    }
    for filename, names in expected.items():
        services = _services(filename)
        for name in names:
            environment = services[name].get("environment") or {}
            assert environment.get(KEY) == PASSTHROUGH, (filename, name)


def test_encryption_key_is_not_baked_into_images_or_given_to_web_services() -> None:
    for filename in ("docker-compose.shared.yml", "docker-compose.yml", "docker-compose.transport-admin.yml",
                     "docker-compose.fuel.yml"):
        for name, service in _services(filename).items():
            assert KEY not in str(service.get("build", {})), (filename, name)
            if name in {"frontend", "transport-admin-web", "fuel-web", "transport-api-gateway", "fuel-api-gateway"}:
                assert KEY not in str(service.get("environment", {})), (filename, name)


def test_prod_env_example_documents_the_key() -> None:
    text = (_root() / ".env.prod.example").read_text(encoding="utf-8")
    assert f"{KEY}=\n" in text
