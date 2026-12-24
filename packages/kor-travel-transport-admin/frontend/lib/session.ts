// 서버 전용. 서명·만료·계정 대조·폐기는 `@kor-travel/ui/admin-session`이 정본이다.
// 쿠키 형식이 예전(`{user, exp}`)과 달라 이 변경을 배포하면 한 번 다시 로그인해야 한다.
import { createAdminAccounts } from "@kor-travel/ui/admin-accounts";
import {
  type AdminSession,
  createAdminSession,
  createMemoryRevocationStore,
  isStrongSessionSecret,
} from "@kor-travel/ui/admin-session";


export const SESSION_COOKIE = "kor_travel_transport_admin_session";
export const SESSION_MAX_AGE = 60 * 60 * 8;
export const SESSION_AUDIENCE = "kor-travel-transport-admin-ui";

export function adminUsername() {
  return process.env.TRANSPORT_UI_USER?.trim() || "admin";
}

/**
 * 관리자 계정. 저장소 파일은 부를 때마다 열고 닫으므로 요청마다 만들어도 된다. 첫 계정은 `TRANSPORT_UI_USER`이고 처음 비밀번호는
 * `TRANSPORT_UI_PASSWORD`의 해시다(원문이면 로그인을 막는다). 저장소를 켜지 않으면 이 계정 하나로 동작한다.
 */
export function adminAccounts() {
  return createAdminAccounts({
    path: process.env.TRANSPORT_UI_PASSWORD_DB,
    username: adminUsername(),
    bootstrapHash: process.env.TRANSPORT_UI_PASSWORD?.trim(),
  });
}

export function sessionSecret() {
  return process.env.TRANSPORT_UI_SESSION_SECRET ?? "";
}

/** 운영과 비밀번호 저장소 사용 시 강한 비밀(32자 이상, 예시·반복 값 아님)이 필요하다. 개발은 비어 있지 않은 비밀이면 된다. */
function usableSecret(): string | undefined {
  const secret = sessionSecret().trim();
  if (!secret) return undefined;
  if ((process.env.NODE_ENV === "production" || process.env.TRANSPORT_UI_PASSWORD_DB !== undefined) && !isStrongSessionSecret(secret)) return undefined;
  return secret;
}

export function loginIsConfigured() {
  return (process.env.TRANSPORT_UI_PASSWORD_DB !== undefined || Boolean(process.env.TRANSPORT_UI_PASSWORD?.trim())) && usableSecret() !== undefined;
}

let session: AdminSession | undefined;

/** 모듈 최상위가 아니라 첫 사용 때 만든다(클라이언트 번들 평가 때 서버 전용 검사를 피한다). */
export function adminSession(): AdminSession {
  session ??= createAdminSession({
    audience: SESSION_AUDIENCE,
    cookieName: SESSION_COOKIE,
    // 강도 판정은 usableSecret이 환경(운영·개발)에 맞춰 한다. 비밀번호 설정이 없으면 세션도 받지 않는다.
    secret: () => (loginIsConfigured() ? usableSecret() : undefined),
    allowWeakSecret: true,
    ttlSeconds: SESSION_MAX_AGE,
    // 예전 쿠키처럼 User-Agent에 묶지 않는다(호출부가 요청 없이 값만 넘긴다).
    bindUserAgent: false,
    // 비밀번호를 바꾸거나 계정을 멈추면 그 전에 받은 세션을 끝낸다. 바꾼 기기에는 새 세션을 준다.
    validFrom: username => adminAccounts().session.validFrom(username),
    passwordChangeRequired: username => adminAccounts().session.passwordChangeRequired(username),
    // 단일 replica다. 번들 층(route·페이지·proxy)이 globalThis의 같은 폐기 표를 공유한다.
    revocations: createMemoryRevocationStore({ key: SESSION_AUDIENCE }),
    https: { forceSecure: process.env.NODE_ENV === "production" },
  });
  return session;
}

export async function createSessionValue(user: string) {
  return adminSession().issue(user);
}
