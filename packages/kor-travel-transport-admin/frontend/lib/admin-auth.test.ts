import { NextRequest } from "next/server";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { adminAuth } from "./admin-auth";

const TOKEN = "t".repeat(40);
const event = { eventType: "login", outcome: "denied", attemptedUsername: "admin", reason: "invalid_credentials", clientIp: "192.0.2.1" } as const;

beforeEach(() => vi.stubEnv("TRANSPORT_ADMIN_WRITE_TOKEN", TOKEN));
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllEnvs(); vi.unstubAllGlobals(); });

it("로그인 결과를 관리자 토큰으로 API 내부 주소에 기록한다", async () => {
  vi.stubEnv("TRANSPORT_API_INTERNAL_URL", "http://api.internal:12302");
  const fetchMock = vi.fn(async () => new Response("{}", { status: 201 }));
  vi.stubGlobal("fetch", fetchMock);
  await adminAuth.record(event);
  const [target, init] = fetchMock.mock.calls[0] as unknown as [URL, RequestInit];
  expect(String(target)).toBe("http://api.internal:12302/v1/admin/auth-events");
  expect(new Headers(init.headers).get("x-transport-admin-token")).toBe(TOKEN);
  expect(JSON.parse(String(init.body))).toEqual({ type: "login", outcome: "failure", username: "admin", reason: "invalid_credentials", client: "192.0.2.1" });
});

it("토큰이 없으면 보내지 않고, 기록 실패는 토큰 없이 로그만 남긴다", async () => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  const fetchMock = vi.fn(async () => new Response("{}", { status: 500 }));
  vi.stubGlobal("fetch", fetchMock);
  await adminAuth.record(event);
  expect(warn).toHaveBeenCalledTimes(1);
  expect(warn.mock.calls.flat().join(" ")).not.toContain(TOKEN);
  vi.stubEnv("TRANSPORT_ADMIN_WRITE_TOKEN", "");
  await adminAuth.record(event);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(warn).toHaveBeenCalledTimes(1);
});

it.each([
  ["1", "false", "1"], ["", "true", "true"], [undefined, "true", "true"], ["0", "true", "0"], ["", "", ""], [undefined, undefined, undefined],
])("프록시 단 수는 새 설정(%s)이 비었을 때만 옛 설정(%s)을 읽는다", (current, legacy, expected) => {
  vi.stubEnv("TRANSPORT_UI_TRUSTED_PROXY_HOPS", current);
  vi.stubEnv("TRANSPORT_UI_TRUST_PROXY", legacy);
  expect(adminAuth.trustedProxyHops()).toBe(expected);
});

it("예전 쿠키를 그대로 받는다", async () => {
  vi.stubEnv("TRANSPORT_UI_PASSWORD", "password");
  vi.stubEnv("TRANSPORT_UI_PASSWORD_DB", undefined);
  vi.stubEnv("TRANSPORT_UI_USER", "admin");
  vi.stubEnv("TRANSPORT_UI_SESSION_SECRET", "x".repeat(32));
  const { adminSession, SESSION_COOKIE } = await import("./session");
  const { createAdminSession, createMemoryRevocationStore } = await import("@kor-travel/ui/admin-session");
  // 이 변경 전의 설정으로 만든 쿠키다.
  const before = await createAdminSession({
    audience: "kor-travel-transport-admin-ui", cookieName: "kor_travel_transport_admin_session", secret: "x".repeat(32),
    allowWeakSecret: true, ttlSeconds: 28_800, bindUserAgent: false, revocations: createMemoryRevocationStore({ key: "before" }),
  }).issue("admin");
  const request = new NextRequest("http://transport.test/", { headers: { cookie: `${SESSION_COOKIE}=${before}` } });
  expect((await adminSession().verifyRequest(request)).status).toBe("valid");
});
