import { NextRequest } from "next/server";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { adminSession, createSessionValue, SESSION_COOKIE } from "@/lib/session";
import { POST } from "./route";

const origin = "https://transport.test";
const request = (cookie = "", from = origin) => new NextRequest("http://127.0.0.1:12305/api/auth/logout", { method: "POST", headers: { origin: from, cookie } });

beforeEach(() => {
  vi.stubEnv("TRANSPORT_UI_PUBLIC_ORIGINS", origin);
  vi.stubEnv("TRANSPORT_UI_USER", "admin");
  vi.stubEnv("TRANSPORT_UI_PASSWORD", "password");
  vi.stubEnv("TRANSPORT_UI_PASSWORD_DB", undefined);
  vi.stubEnv("TRANSPORT_UI_SESSION_SECRET", "x".repeat(32));
});
afterEach(() => vi.unstubAllEnvs());

it("세션을 폐기하고 지금 주소를 바꾸지 않는 상대 경로로 로그인 화면에 보낸다", async () => {
  const session = await createSessionValue("admin");
  const status = async () => (await adminSession().verify(session)).status;
  expect(await status()).toBe("valid");
  const response = await POST(request(`${SESSION_COOKIE}=${session}`));
  expect([response.status, response.headers.get("location")]).toEqual([303, "/login"]);
  expect(response.headers.get("set-cookie")).toContain("Max-Age=0");
  expect(await status()).toBe("invalid");
});

it("다른 출처의 로그아웃은 거절한다", async () => {
  expect((await POST(request("", "https://other.test"))).status).toBe(403);
});
