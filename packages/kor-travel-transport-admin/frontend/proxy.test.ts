import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { proxy } from "./proxy";

function request(path: string, method = "GET") {
  return new NextRequest(`https://fuel.digitie.mywire.org${path}`, { method, headers: { cookie: "kor_travel_transport_admin_session=old-admin-cookie" } });
}
afterEach(() => vi.unstubAllEnvs());
describe("공개 유가 전용 실행", () => {
  it("루트는 공개 지도로 rewrite하며 지도 자산과 BFF만 허용한다", async () => {
    vi.stubEnv("TRANSPORT_UI_MODE", "fuel");
    expect((await proxy(request("/?product=B027"))).headers.get("x-middleware-rewrite")).toBe("https://fuel.digitie.mywire.org/public/fuel?product=B027");
    for (const path of ["/public/fuel", "/api/public/fuel/places", "/_next/static/test.js", "/maplibre/maplibre-gl-worker.mjs", "/fuel-brands/sk.gif", "/favicon.ico"]) {
      expect((await proxy(request(path))).headers.get("x-middleware-next")).toBe("1");
    }
  });
  it("지역별 통계는 /statistics로 열고 query를 유지한다", async () => {
    vi.stubEnv("TRANSPORT_UI_MODE", "fuel");
    expect((await proxy(request("/statistics?scope=sido&product=D047"))).headers.get("x-middleware-rewrite")).toBe("https://fuel.digitie.mywire.org/public/fuel/statistics?scope=sido&product=D047");
    expect((await proxy(request("/public/fuel/statistics"))).headers.get("x-middleware-next")).toBe("1");
    expect((await proxy(request("/statistics", "POST"))).status).toBe(405);
    for (const path of ["/statistics/x", "/fuel/statistics", "/public/fuel/statistics/x"]) expect((await proxy(request(path))).status).toBe(404);
  });
  it("관리자 cookie가 있어도 관리자·인증·범용 API와 쓰기를 열지 않는다", async () => {
    vi.stubEnv("TRANSPORT_UI_MODE", "fuel");
    for (const path of ["/login", "/fuel", "/api/auth/login", "/api/transport/transport/fuel/stations", "/api/admin/place-locations"]) expect((await proxy(request(path))).status).toBe(404);
    expect((await proxy(request("/api/public/fuel/places", "POST"))).status).toBe(405);
    expect((await proxy(request("/", "POST"))).status).toBe(405);
  });
  it("주변 유가 BFF는 POST와 OPTIONS만 허용한다", async () => {
    vi.stubEnv("TRANSPORT_UI_MODE", "fuel");
    const path = "/api/public/fuel/nearby";
    for (const method of ["POST", "OPTIONS"]) expect((await proxy(request(path, method))).headers.get("x-middleware-next")).toBe("1");
    for (const method of ["GET", "HEAD", "PUT"]) {
      const response = await proxy(request(path, method));
      expect(response.status).toBe(405);
      expect(response.headers.get("allow")).toBe("POST, OPTIONS");
    }
  });
  it("기존 관리자 실행의 로그인 전환은 유지한다", async () => {
    vi.stubEnv("TRANSPORT_UI_MODE", "admin");
    const result = await proxy(new NextRequest("https://transport.test/fuel"));
    expect(result.status).toBe(307);
    expect(result.headers.get("location")).toContain("/login?next=");
  });
});

describe("관리자 세션 확인", () => {
  it("쿠키가 있어도 서명이 맞지 않으면 로그인으로 보낸다", async () => {
    vi.stubEnv("TRANSPORT_UI_MODE", "admin");
    vi.stubEnv("TRANSPORT_UI_PASSWORD", "password");
    vi.stubEnv("TRANSPORT_UI_SESSION_SECRET", "transport-proxy-test-secret-0123456789");
    const forged = await proxy(new NextRequest("https://transport.test/fuel", { headers: { cookie: "kor_travel_transport_admin_session=forged.value" } }));
    expect(forged.status).toBe(307);
    const { createSessionValue } = await import("@/lib/session");
    const valid = await proxy(new NextRequest("https://transport.test/fuel", { headers: { cookie: `kor_travel_transport_admin_session=${await createSessionValue("admin")}` } }));
    expect(valid.headers.get("x-middleware-next")).toBe("1");
  });
});
