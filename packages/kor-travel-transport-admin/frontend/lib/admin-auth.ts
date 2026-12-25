// 서버 전용. 로그인, 로그아웃, 비밀번호 변경, 화면 진입 검사가 함께 쓰는 설정이다. 순서와 응답은 `@kor-travel/ui/admin-auth`가 정한다.
import type { AdminAuthOptions } from "@kor-travel/ui/admin-auth";
import { createAuthAuditRecorder, createHttpAuthAuditSink } from "@kor-travel/ui/admin-auth-audit";
import { createAdminLoginLimit } from "@kor-travel/ui/admin-login-limit";
import { trustedProxyHopsSetting } from "@kor-travel/ui/admin-request";

import { adminTokenHeaders, opsAdminToken } from "./ops-admin";
import { adminOrigin } from "./origin";
import { adminAccounts, adminSession, SESSION_AUDIENCE } from "./session";

const send = createHttpAuthAuditSink({
  url: () => new URL("/v1/admin/auth-events", process.env.TRANSPORT_API_INTERNAL_URL ?? "http://127.0.0.1:12302"),
  headers: () => adminTokenHeaders(opsAdminToken() ?? ""),
  format: "record",
});

export const adminAuth: AdminAuthOptions = {
  session: adminSession,
  username: attempted => adminAccounts().login.username(attempted),
  origin: adminOrigin,
  trustedProxyHops: () => trustedProxyHopsSetting(process.env.TRANSPORT_UI_TRUSTED_PROXY_HOPS, process.env.TRANSPORT_UI_TRUST_PROXY),
  record: createAuthAuditRecorder({
    // 관리자 토큰이 없는 배포(개발, 시험)는 관리 API가 닫혀 있어 기록하지 않는다.
    send: async (event, signal) => { if (opsAdminToken()) await send(event, signal); },
    onFailure: (event, cause) => console.warn(`[admin-auth] 로그인 기록 실패 event=${event.eventType} cause=${cause}`),
  }),
};

/** 로그인과 계정 관리의 비밀번호 확인이 실패 횟수를 함께 센다. */
export const loginLimit = createAdminLoginLimit({ key: SESSION_AUDIENCE, perAccount: true });
