import { opsAdminToken } from "./ops-admin";

/** 관리 화면 로그인·로그아웃 기록(`POST /v1/admin/auth-events`, 관리자 토큰). 모양은 공용 AuthEventRecord와 같다. */
export type AdminAuthEvent = {
  type: "login" | "logout";
  outcome: "success" | "failure";
  username?: string | null;
  reason?: string | null;
  client?: string | null;
};

/** 기록은 로그인 응답을 오래 붙잡지 않는다. */
const RECORD_TIMEOUT_MS = 2_000;

function printable(value: string | null | undefined, max: number) {
  // eslint-disable-next-line no-control-regex -- 제어 문자를 지워 API 검증(출력 가능 문자)에 맞춘다.
  const text = (value ?? "").replace(/[\u0000-\u001f\u007f]/g, "").trim().slice(0, max);
  return text || null;
}

/**
 * 로그인·로그아웃을 API에 남긴다. 실패(토큰 미설정·API 오류·시간 초과)는 로그만 남기고 삼킨다 —
 * 기록 실패로 로그인·로그아웃을 막지 않는다. 비밀번호·세션 값은 보내지 않는다.
 */
export async function recordAdminAuthEvent(event: AdminAuthEvent): Promise<void> {
  const token = opsAdminToken();
  // 관리자 토큰이 없는 배포(개발·시험)는 관리 API 자체가 닫혀 있다 — 기록하지 않는다.
  if (!token) return;
  const body = JSON.stringify({
    type: event.type,
    outcome: event.outcome,
    username: printable(event.username, 128),
    reason: event.reason ?? null,
    client: printable(event.client, 128),
  });
  try {
    const target = new URL("/v1/admin/auth-events", process.env.TRANSPORT_API_INTERNAL_URL ?? "http://127.0.0.1:12302");
    const response = await fetch(target, {
      method: "POST",
      cache: "no-store",
      headers: { "content-type": "application/json", "x-transport-admin-token": token },
      body,
      signal: AbortSignal.timeout(RECORD_TIMEOUT_MS),
    });
    if (!response.ok) console.warn(`[admin-auth-events] 로그인 기록 실패 status=${response.status}`);
  } catch (error) {
    console.warn(`[admin-auth-events] 로그인 기록 실패 error=${error instanceof Error ? error.name : "unknown"}`);
  }
}
