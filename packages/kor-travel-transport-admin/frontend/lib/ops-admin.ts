import { createHash, randomUUID } from "node:crypto";

import type { Admin } from "./auth";

/** 관리 헤더를 API 규약의 이름과 옛 이름으로 함께 보낸다. 값이 다르면 API가 거절하므로 한곳에서 만든다. */
export function adminTokenHeaders(token: string) {
  return { "x-kor-travel-transport-admin-proxy-secret": token, "x-transport-admin-token": token };
}

function actorHeaders(actor: string) {
  return { "x-kor-travel-transport-actor": actor, "x-transport-admin-actor": actor };
}

/** 계정의 권한. 판정은 API(`backend/app/core/admin_roles.py`)가 한다. */
function rolesHeaders(roles: Admin["roles"]) {
  const value = roles.join(",");
  return { "x-kor-travel-transport-roles": value, "x-transport-admin-roles": value };
}

/** 관리 API(`/v1/admin/*`, `/v1/transport/admin/*`)에 싣는 토큰, 계정 이름, 권한. */
export function adminHeaders({ actor, roles }: Admin, token: string) {
  return {
    ...adminTokenHeaders(token),
    // 한글 등 Latin-1 밖 이름도 HTTP 헤더에 실을 수 있게 퍼센트 인코딩한다(API가 표시용으로 되돌린다).
    ...actorHeaders(encodeURIComponent(actor)),
    ...rolesHeaders(roles),
  };
}

export function opsAdminHeaders({ actor, roles }: Admin, token: string, requestId = randomUUID()) {
  return new Headers({
    accept: "application/json, application/problem+json",
    "x-request-id": requestId,
    ...adminTokenHeaders(token),
    ...actorHeaders(createHash("sha256").update("transport/ops/admin\0").update(actor).digest("hex")),
    // 바꾼 기록에 보일 이름. 권한과 소유 확인은 위의 해시로만 한다.
    "x-kor-travel-transport-actor-name": encodeURIComponent(actor),
    "x-transport-admin-actor-name": encodeURIComponent(actor),
    ...rolesHeaders(roles),
  });
}

export function opsAdminToken() {
  const token = process.env.TRANSPORT_ADMIN_WRITE_TOKEN ?? "";
  return /^[!-~]{32,512}$/.test(token) ? token : null;
}

export function opsApiOrigin() {
  try {
    const base = new URL(process.env.TRANSPORT_API_INTERNAL_URL ?? "http://127.0.0.1:12302");
    return ["http:", "https:"].includes(base.protocol) && !base.username && !base.password ? base : null;
  } catch {
    return null;
  }
}

export function opsLiveUrl(raw = process.env.TRANSPORT_OPS_LIVE_URL ?? "") {
  try {
    const url = new URL(raw);
    if (url.pathname !== "/v1/ops/live" || url.search || url.hash || url.username || url.password) return null;
    const loopback = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
    return url.protocol === "wss:" || (url.protocol === "ws:" && loopback) ? url.href : null;
  } catch {
    return null;
  }
}
