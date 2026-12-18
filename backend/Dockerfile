# MCP Apps는 빌더 CPU에서 무비밀 단일 HTML로 묶고, Python 런타임에는 결과만 복사한다.
FROM --platform=$BUILDPLATFORM node:26.13.1-alpine@sha256:6bd9ab43c0ec0190ca7b2d193906cb8b7edf6e7f4afa43ddeccd6452710bffb5 AS fuel-mcp-ui
WORKDIR /ui/packages/kor-travel-fuel-mcp-ui
COPY packages/kor-travel-fuel-mcp-ui/package.json packages/kor-travel-fuel-mcp-ui/package-lock.json packages/kor-travel-fuel-mcp-ui/.npmrc ./
COPY packages/kor-travel-transport-admin/frontend/vendor/kor-travel-tokens-1.6.1.tgz packages/kor-travel-transport-admin/frontend/vendor/kor-travel-ui-1.6.1.tgz packages/kor-travel-transport-admin/frontend/vendor/vworld-map-core-1.1.0.tgz packages/kor-travel-transport-admin/frontend/vendor/vworld-map-web-1.1.0.tgz /ui/packages/kor-travel-transport-admin/frontend/vendor/
RUN --mount=type=cache,id=kor-travel-web-npm-v2,target=/root/.npm,sharing=locked \
    npm install --global npm@12.0.1 \
    && npm ci --engine-strict --prefer-offline --no-audit --no-fund
COPY packages/kor-travel-fuel-mcp-ui/build.mjs packages/kor-travel-fuel-mcp-ui/tsconfig.json ./
COPY packages/kor-travel-fuel-mcp-ui/src ./src
COPY packages/kor-travel-transport-admin/frontend/app/transport-palette.css /ui/packages/kor-travel-transport-admin/frontend/app/transport-palette.css
COPY packages/kor-travel-transport-admin/frontend/lib/fuel-station-links.ts /ui/packages/kor-travel-transport-admin/frontend/lib/fuel-station-links.ts
RUN npm run type-check && npm run build

# 무비밀 UI 산출물만 꺼내는 검증 target. Python 런타임 이미지와 별개다.
FROM scratch AS fuel-mcp-ui-export
COPY --from=fuel-mcp-ui /ui/backend/app/fuel_widget/index.html /index.html

FROM ghcr.io/astral-sh/uv:0.11.21@sha256:ff07b86af50d4d9391d9daf4ff89ce427bc544f9aae87057e69a1cc0aa369946 AS uv
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    PATH="/opt/venv/bin:$PATH"
COPY --from=uv /uv /uvx /bin/
RUN python -m venv /opt/venv

WORKDIR /app

# pg_dump/pg_restore(backup_restore.py)는 공용 PG 서버와 같은 major(18)여야 한다 — Debian 기본
# postgresql-client는 배포판 major(trixie=17)라 18 서버를 덤프하지 못한다. PGDG에서 major를 명시한다.
RUN apt-get update \
    && apt-get install --no-install-recommends -y ca-certificates curl \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    && . /etc/os-release \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main" > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install --no-install-recommends -y git postgresql-client-18 libgdal-dev g++ \
    && rm -rf /var/lib/apt/lists/*

# GDAL binding은 시스템 ABI에 맞추되 소스 변경마다 native 재컴파일하지 않는다.
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir "GDAL==$(gdal-config --version)"

COPY --chmod=0644 backend/pyproject.toml backend/uv.lock /app/

RUN --mount=type=cache,id=transport-pip-py312,target=/root/.cache/pip,sharing=locked \
    uv export --locked --extra dev --no-emit-project --no-hashes \
        --format requirements.txt --output-file /tmp/backend-requirements.txt \
    && GDAL_VERSION="$(gdal-config --version)" \
    && WHEEL_CACHE_ABI="$(python -I -c 'import os, sysconfig; abi=sysconfig.get_config_var("SOABI"); libc=os.confstr("CS_GNU_LIBC_VERSION"); assert abi and libc; print(abi+"-"+libc.replace(" ", "-"))')" \
    && env -u PIP_NO_CACHE_DIR \
         PIP_CACHE_DIR="/root/.cache/pip/${WHEEL_CACHE_ABI}-gdal-${GDAL_VERSION}" \
         python -m pip install --no-deps -r /tmp/backend-requirements.txt

# Opinet의 실험적 지역별 화면 수집기가 사용하는 Chromium과 Linux 런타임을
# 이미지에 포함한다. 수집기는 TRANSPORT_COLLECTION_ENABLED=true일 때만 실행된다.
RUN playwright install --with-deps chromium

COPY backend /app
COPY --from=fuel-mcp-ui /ui/backend/app/fuel_widget/index.html /app/app/fuel_widget/index.html
COPY scripts /app/scripts
# Backend regression container also verifies the committed shared Dagster environment contract.
# This file contains no credentials; runtime secrets stay in the host-only env file.
COPY docker-compose.shared.yml /app/compose-contract/docker-compose.shared.yml

RUN --mount=type=cache,id=transport-pip-py312,target=/root/.cache/pip,sharing=locked \
    GDAL_VERSION="$(gdal-config --version)" \
    && WHEEL_CACHE_ABI="$(python -I -c 'import os, sysconfig; abi=sysconfig.get_config_var("SOABI"); libc=os.confstr("CS_GNU_LIBC_VERSION"); assert abi and libc; print(abi+"-"+libc.replace(" ", "-"))')" \
    && env -u PIP_NO_CACHE_DIR \
         PIP_CACHE_DIR="/root/.cache/pip/${WHEEL_CACHE_ABI}-gdal-${GDAL_VERSION}" \
         python -m pip install -e ".[dev]" --no-deps && pip check

# 최종 인터프리터의 stdlib과 앱 소스(/app/app)를 root 권한에서 미리 컴파일한다. 런타임에서 이 helper를 호출하지 않는다(무효 cache의
# 암묵적 컴파일은 별도). `PYTHONDONTWRITEBYTECODE=1`이라 .pyc가 없으면 Dagster run worker·step·API 프로세스가 뜰 때마다 앱 모듈을
# 소스에서 다시 컴파일했다(2026-11-24 보고서 RT-14, 2026-12-11 DAGSTER-RUN-OVERHEAD). checked-hash는 소스 해시를 확인하므로 소스가
# 바뀐(마운트된) 경우 낡은 bytecode를 쓰지 않는다. site-packages는 pip 설치가 이미 컴파일한다(앱 소스는 공용 helper의 --source).
RUN python -I -m kortravelcommon.build_bytecode --stdlib --source /app/app

COPY .env.prod.example /app/compose-contract/.env.prod.example
COPY docs/openapi.json /app/compose-contract/openapi.json
# 이미지 안의 기존 regression도 네 역할 Dockerfile 계약을 같은 소스에서 검사한다.
COPY frontend/Dockerfile /app/compose-contract/frontend/Dockerfile
COPY docker-compose.yml /app/compose-contract/docker-compose.yml
COPY docker-compose.transport-admin.yml /app/compose-contract/docker-compose.transport-admin.yml
# 회귀 컨테이너에서 legacy DB와 실험 fixture의 간격을 구분해 확인한다.
COPY docker-compose.db.yml docker-compose.live.yml /app/compose-contract/
# Odroid code-server 포트 overlay 계약(test_transport_override_contract.py)도 같은 무비밀 계약 사본으로 둔다.
COPY transport.override.yml /app/compose-contract/transport.override.yml
COPY deploy/transport-admin /app/compose-contract/deploy/transport-admin
COPY docker-compose.fuel.yml /app/compose-contract/docker-compose.fuel.yml
COPY deploy/transport-fuel /app/compose-contract/deploy/transport-fuel
COPY packages/kor-travel-transport-admin/frontend /app/compose-contract/packages/kor-travel-transport-admin/frontend

COPY backend/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh && mkdir -p /app/backups

ARG RELEASE_SHA=unknown
ENV RELEASE_SHA=${RELEASE_SHA}

EXPOSE 8000

ENTRYPOINT ["/entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--ws-ping-interval", "20", "--ws-ping-timeout", "20", "--ws-max-size", "16384"]
