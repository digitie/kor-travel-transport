# 베이스: common 권장안(docs/standards/container-base-images.md §3·§4) node:26.15.1-trixie-slim + multi-arch index digest
# (linux/amd64·linux/arm64 포함, 2026-12-19 확인). 옛 alpine(musl)에서 옮겼다 — native 모듈은 glibc(-gnu) 판을 쓴다.
# Next.js 빌드는 builder CPU에서 실행한다. 실행 파일에 CPU별 native 모듈이 없어 결과를 모든 CPU에서 쓴다.
FROM --platform=$BUILDPLATFORM node:26.15.1-trixie-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS dependencies
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
COPY frontend/vendor ./vendor
COPY frontend/.npmrc ./.npmrc
RUN --mount=type=cache,id=kor-travel-web-npm-v2,target=/root/.npm,sharing=locked \
    npm install --global npm@12.2.3 \
    && npm ci --engine-strict --prefer-offline --no-audit --no-fund

FROM dependencies AS builder
ARG BUILDARCH
WORKDIR /app

ARG NEXT_PUBLIC_API_BASE_URL=""
ARG NEXT_PUBLIC_API_PORT="8000"

ENV NEXT_PUBLIC_API_BASE_URL=${NEXT_PUBLIC_API_BASE_URL}
ENV NEXT_PUBLIC_API_PORT=${NEXT_PUBLIC_API_PORT}
ENV BACKEND_INTERNAL_URL=http://localhost:8000

COPY frontend /app

RUN npm run check:dependencies
RUN --mount=type=cache,id=kor-travel-transport-public-next-v2-${BUILDARCH},target=/app/.next/cache,sharing=locked \
    npm run build

# public/은 현재 tracked 파일이 없다. COPY가 없는 경로에 의존하지 않게 준비한다.
RUN mkdir -p /app/public

FROM node:26.15.1-trixie-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS runner
# Compose healthcheck가 점검마다 Node를 띄우지 않고 curl을 exec 형식으로 부른다(H1, 이미지 +5.4MB).
# Debian 저장소 판은 베이스 digest가 고정한 trixie를 따른다. 설치는 정적 스크립트로 한다(Common Node guard).
COPY deploy/healthcheck-curl/install.sh /tmp/install-healthcheck-curl.sh
RUN sh /tmp/install-healthcheck-curl.sh && rm /tmp/install-healthcheck-curl.sh
WORKDIR /app
ARG NEXT_PUBLIC_API_BASE_URL=""
ARG NEXT_PUBLIC_API_PORT="8000"
ARG RELEASE_SHA=unknown
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000 \
    NEXT_PUBLIC_API_BASE_URL=${NEXT_PUBLIC_API_BASE_URL} \
    NEXT_PUBLIC_API_PORT=${NEXT_PUBLIC_API_PORT} \
    BACKEND_INTERNAL_URL=http://localhost:8000 \
    RELEASE_SHA=${RELEASE_SHA}
# Next standalone이 고른 실행 파일만 담는다(common container-base-images §6.4). 개발 도구와 소스는 없다.
COPY --from=builder --chown=node:node /app/.next/standalone ./
COPY --from=builder --chown=node:node /app/public ./public
COPY --from=builder --chown=node:node /app/.next/static ./.next/static
COPY scripts/verify-web-runtime.cjs /app/verify-web-runtime.cjs
USER node
EXPOSE 3000
CMD ["node", "server.js"]
