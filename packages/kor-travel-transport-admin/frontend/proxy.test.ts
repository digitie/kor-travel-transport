import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createSessionValue, SESSION_COOKIE } from "./lib/session";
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
  it("내 차는 공개 Fuel·EV 웹에만 있고 관리 화면에서는 404다", async () => {
    for (const mode of ["fuel", "ev"]) {
      vi.stubEnv("TRANSPORT_UI_MODE", mode);
      for (const method of ["GET", "POST", "DELETE"]) expect((await proxy(request("/api/my-car", method))).headers.get("x-middleware-next")).toBe("1");
      expect((await proxy(request("/api/my-car/refresh", "POST"))).headers.get("x-middleware-next")).toBe("1");
      expect((await proxy(request("/api/my-cars"))).status).toBe(404);
    }
    vi.stubEnv("TRANSPORT_UI_MODE", "");
    expect((await proxy(request("/api/my-car"))).status).toBe(404);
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
});

describe("관리 화면", () => {
  const visit = (path: string, session?: string) => proxy(new NextRequest(`https://transport.test${path}`, {
    headers: session ? { cookie: `${SESSION_COOKIE}=${session}` } : {},
  }));
  beforeEach(() => {
    vi.stubEnv("TRANSPORT_UI_MODE", "admin");
    vi.stubEnv("TRANSPORT_UI_USER", "admin");
    vi.stubEnv("TRANSPORT_UI_PASSWORD", "password");
    vi.stubEnv("TRANSPORT_UI_PASSWORD_DB", undefined);
    vi.stubEnv("TRANSPORT_UI_SESSION_SECRET", "x".repeat(32));
  });
  it("세션이 없거나 서명이 틀리면 로그인 화면으로 보낸다. 쿠키 이름만으로는 들어가지 못한다", async () => {
    vi.stubEnv("TRANSPORT_UI_USER", "other");
    const other = await createSessionValue("other");
    vi.stubEnv("TRANSPORT_UI_USER", "admin");
    for (const session of [undefined, "old-admin-cookie", `${await createSessionValue("admin")}x`, other]) {
      const response = await visit("/fuel?tab=map", session);
      expect(response.status).toBe(307);
      expect(new URL(response.headers.get("location")!).href).toBe("https://transport.test/login?next=%2Ffuel%3Ftab%3Dmap");
    }
  });
  it("로그인한 세션은 들어가고, 로그인 화면을 열면 가려던 화면으로 보낸다", async () => {
    const session = await createSessionValue("admin");
    expect((await visit("/fuel", session)).headers.get("x-middleware-next")).toBe("1");
    expect((await visit("/login?next=%2Fops", session)).headers.get("location")).toBe("https://transport.test/ops");
    expect((await visit("/login?next=https%3A%2F%2Fbad.example", session)).headers.get("location")).toBe("https://transport.test/");
  });
  it("세션 없이 통과하는 경로는 로그인 화면, 저마다 확인하는 API, 빌드 자산뿐이다", async () => {
    const paths = ["/", "/login", "/loginx", "/login/x", "/settings", "/ops", "/public/fuel", "/public/ev", "/fuel-brands/sk.gif", "/maplibre/maplibre-gl-worker.mjs", "/api/auth/login", "/api/ops/actions", "/_next/static/test.js"];
    const open = [];
    for (const path of paths) if ((await visit(path)).headers.get("x-middleware-next") === "1") open.push(path);
    expect(open).toEqual(["/login", "/api/auth/login", "/api/ops/actions", "/_next/static/test.js"]);
  });
});

describe("공개 전기차 지도", () => {
  it("관리자 쿠키와 무관하게 루트·정적 자산·충전소 조회만 연다", async () => {
    vi.stubEnv("TRANSPORT_UI_MODE", "ev");
    expect((await proxy(request("/"))).headers.get("x-middleware-rewrite")).toMatch(/\/public\/ev$/);
    for (const path of ["/login", "/admin", "/ev-stations", "/api/auth/login", "/api/transport/transport/ev/stations",
      "/api/public/fuel/places", "/v1/service/exports/ev-stations", "/api/public/ev/stations/A/collect",
      "/api/public/ev/stations/%2f", "/api/public/ev/map/x", "/public/fuel", "/_next/image", "/_next/data/build/admin.json"]) {
      expect((await proxy(request(path))).status).toBe(404);
    }
    for (const path of ["/public/ev", "/_next/static/chunks/map.js", "/maplibre/maplibre-gl-worker.mjs", "/api/public/ev/stations/A_01", "/api/public/ev/map",
      "/api/public/ev/search"]) {
      expect((await proxy(request(path))).headers.get("x-middleware-next")).toBe("1");
    }
    for (const method of ["GET", "HEAD", "OPTIONS"]) expect((await proxy(request("/api/public/ev/stations", method))).status).toBe(200);
    for (const path of ["/", "/api/public/ev/stations"]) expect((await proxy(request(path, "POST"))).status).toBe(405);
  });
});

it("Fuel은 Android 앱 링크 인증 문서 하나만 공개한다", async () => {
  vi.stubEnv("TRANSPORT_UI_MODE", "fuel");
  const path = "/.well-known/assetlinks.json";
  const response = await proxy(request(path));
  expect(response.status).toBe(200);
  expect(response.headers.get("content-type")).toContain("application/json");
  expect(await response.json()).toEqual([{
    relation: ["delegate_permission/common.handle_all_urls"],
    target: { namespace: "android_app", package_name: "org.digitie.fuel", sha256_cert_fingerprints: [expect.stringMatching(/^([A-F0-9]{2}:){31}[A-F0-9]{2}$/)] },
  }]);
  const head = await proxy(request(path, "HEAD"));
  expect(head.status).toBe(200);
  expect(head.headers.get("content-type")).toContain("application/json");
  expect((await proxy(request(path, "POST"))).status).toBe(405);
  expect((await proxy(request("/.well-known/other"))).status).toBe(404);
});
