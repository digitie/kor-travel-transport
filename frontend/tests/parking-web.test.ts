import { createHmac } from "node:crypto";
import { NextRequest } from "next/server";

const origin = "https://pr.digitie.mywire.org";
const base = "http://127.0.0.1:12302";
const cookie = "__Host-kt-parking=" + "a".repeat(43);
const check = base + "/map-auth/parking/check";
const token = "synthetic-parking-only-".repeat(2);
const proof = createHmac("sha256", token).update("transport-parking-web-v1").digest("hex");
const bootstrap = "v1/dashboard/bootstrap";
const fees = "v1/fees/calculate";
const getPaths = [bootstrap, "v1/dashboard/analytics", "v1/flights/status", "v1/parking/analytics/timeseries"];
const mock = vi.fn<(url: string, init: RequestInit) => Promise<Response>>(async url =>
  url === check ? new Response(null, { status: 204 }) :
  Response.json({ ok: true }, { headers: { "x-transport-read-proof": proof, "set-cookie": "ignored=1" } }));

async function send(path: string, options: NonNullable<ConstructorParameters<typeof NextRequest>[1]> = {}, route = path.split("?")[0]) {
  const { GET, POST } = await import("@/app/api/backend/[...path]/route");
  const handler = options.method === "POST" ? POST : GET;
  return handler(new NextRequest(origin + "/api/backend/" + path, options),
    { params: Promise.resolve({ path: route.split("/") }) });
}

describe("주차 웹 서버 전용 증명", () => {
  beforeEach(() => {
    vi.resetModules();
    mock.mockClear();
    vi.stubGlobal("fetch", mock);
    vi.stubEnv("BACKEND_INTERNAL_URL", base);
    vi.stubEnv("TRANSPORT_PARKING_WEB_TOKEN", token);
    vi.stubEnv("TRANSPORT_PARKING_WEB_ORIGINS", origin);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  test("공항 화면 다섯 조회만 서버 증명을 받고 요청자 쿠키·전달 호스트는 버린다", async () => {
    for (const path of [...getPaths.map(p => p + "?airport_code=GMP"), "v1/admin/collector-status"]) {
      const response = await send(path, { headers: { cookie: "unused=1; " + cookie, "x-forwarded-host": "untrusted.example" } });
      expect(response.status).toBe(200);
      expect(response.headers.has("x-transport-read-proof")).toBe(false);
      expect(response.headers.has("set-cookie")).toBe(false);
      const [url, init] = mock.mock.calls.at(-1)!;
      const [checkUrl, checked] = mock.mock.calls.at(-2)!;
      expect(checkUrl).toBe(check);
      expect(checked).toMatchObject({ method: "GET", redirect: "error", cache: "no-store" });
      expect(Object.fromEntries(new Headers(checked.headers))).toEqual({ cookie });
      expect(url).toBe(base + "/" + path);
      expect(init.redirect).toBe("manual");
      const headers = new Headers(init.headers);
      expect(headers.get("x-transport-read-proof") === proof).toBe(true);
      expect([...headers.keys()].sort()).toEqual(["accept", "x-transport-listener", "x-transport-read-proof"]);
    }
  });

  test("로그인 없이 직접 조회·계산하거나 다른 앱 쿠키를 제시해도 증명을 발급하지 않는다", async () => {
    for (const path of [...getPaths, "v1/admin/collector-status", fees]) {
      for (const value of ["", cookie.replace("parking", "fuel"), cookie + "; " + cookie]) {
        const headers = { origin, cookie: value, "content-type": "application/json" };
        const response = await send(path, path === fees ? { headers, method: "POST", body: "{}" } : { headers });
        expect(response.status).toBe(401);
      }
    }
    expect(mock).not.toHaveBeenCalled();
  });

  test.each([200, 302, 401, 403, 500, 503])("check %i이면 조회·요금 모두 거부한다", async status => {
    for (const path of [bootstrap, fees]) {
      mock.mockResolvedValueOnce(new Response(null, { status }));
      const headers = { origin, cookie, "content-type": "application/json" };
      const response = await send(path, path === fees ? { headers, method: "POST", body: "{}" } : { headers });
      expect(response.status).toBe(status === 401 ? 401 : 503);
    }
    expect(mock.mock.calls.map(([url]) => url)).toEqual([check, check]);
  });

  test("인증 확인 장애와 서버 설정 누락 때 일반 프록시와 압축 이력으로 우회할 수 없다", async () => {
    mock.mockRejectedValueOnce(new Error("unavailable"));
    expect((await send(bootstrap, { headers: { cookie } })).status).toBe(503);
    vi.stubEnv("TRANSPORT_PARKING_WEB_TOKEN", "");
    expect((await send("v1/airports")).status).toBe(401);
    expect((await send("v1/parking/history")).status).toBe(401);
    const { default: fullHistory } = await import("@/pages/api/full-history");
    const res = { statusCode: 0, setHeader: vi.fn(), end: vi.fn() };
    await fullHistory({ headers: {}, url: "/api/full-history" } as Parameters<typeof fullHistory>[0],
      res as unknown as Parameters<typeof fullHistory>[1]);
    expect(res.statusCode).toBe(401);
    expect(mock).toHaveBeenCalledTimes(1);
  });

  test.each(["미설정", "설정"])("주차 자격 %s 상태에서도 health는 인증·쿼리 없이 GET만 전달한다", async mode => {
    if (mode === "미설정") vi.stubEnv("TRANSPORT_PARKING_WEB_TOKEN", "");
    const response = await send("health?key=untrusted", { headers: {
      "x-transport-read-proof": "untrusted", "x-ktt-api-key": "untrusted", authorization: "untrusted",
      "x-transport-admin-token": "untrusted", cookie: "ignored=1", "x-forwarded-host": "untrusted.example",
    } });
    expect(response.status).toBe(200);
    expect(response.headers.has("x-transport-read-proof")).toBe(false);
    const [url, init] = mock.mock.calls[0];
    expect(url).toBe(base + "/health");
    expect(init.method).toBe("GET");
    expect(Object.fromEntries(new Headers(init.headers))).toEqual({
      accept: "application/json", "x-transport-listener": "public",
    });
    expect((await send("health", { method: "POST" })).status).toBe(404);
    expect((await send("health", { method: "HEAD" })).status).toBe(404);
    expect(mock).toHaveBeenCalledTimes(1);
  });

  test("경로 치환·다른 발급자·지도·이력·관리 요청은 서버 호출 전에 차단한다", async () => {
    for (const path of ["v1/transport/ev/map", "v1/transport/fuel/stations", "v1/admin/backups",
      "v1/parking/history", "v1/parking/history?limit=1", "v1/airports", fees,
      bootstrap + "?key=fake", bootstrap + "?airport_code=A&airport_code=B"]) {
      expect((await send(path)).status).toBeGreaterThanOrEqual(400);
    }
    for (const name of ["x-transport-read-proof", "x-transport-map-client", "x-ktt-api-key", "authorization",
      "x-transport-admin-token", "x-http-method-override"]) {
      expect((await send(bootstrap, { headers: { [name]: "fake" } })).status).toBe(403);
    }
    expect((await send("v1/other", {}, bootstrap)).status).toBe(404);
    expect((await send(bootstrap, { method: "HEAD" })).status).toBe(404);
    vi.stubEnv("TRANSPORT_PARKING_WEB_TOKEN", "");
    expect((await send(bootstrap)).status).toBe(503);
    vi.stubEnv("TRANSPORT_PARKING_WEB_TOKEN", token);
    vi.stubEnv("BACKEND_INTERNAL_URL", "https://foreign.example");
    vi.resetModules();
    expect((await send(bootstrap)).status).toBe(503);
    expect(mock).not.toHaveBeenCalled();
  });

  test("같은 출처의 작은 JSON 요금 계산만 허용하고 전송량과 실제 필드를 검사한다", async () => {
    const headers = { origin, cookie, "content-type": "application/json" };
    const post = { method: "POST", headers, body: JSON.stringify({ airport_code: "GMP" }) };
    for (const options of [
      { ...post, headers: { ...headers, origin: "https://other.example" } },
      { ...post, headers: { ...headers, origin: "" } },
      { ...post, headers: { ...headers, "content-type": "text/plain" } },
      { ...post, body: " ".repeat(4100) + post.body }, { ...post, body: '{"key":"fake"}' },
    ]) {
      expect((await send(fees, options)).status).toBeGreaterThanOrEqual(400);
    }
    expect(mock).not.toHaveBeenCalled();
    expect((await send(fees, post)).status).toBe(200);
    expect(mock.mock.calls[0][0]).toBe(check);
    expect(Object.fromEntries(new Headers(mock.mock.calls[0][1].headers))).toEqual({ origin, cookie });
    const [, init] = mock.mock.calls[1];
    expect(init.body).toBe(post.body);
    expect(new Headers(init.headers).get("x-transport-read-proof") === proof).toBe(true);
  });
});

test("웹 서버의 앞단은 설정과 무관하게 원본 이력과 다른 앱·메서드를 rewrite 전에 거부한다", async () => {
  const { proxy } = await import("@/proxy");
  for (const path of ["/api/full-history", "/api/backend/v1/parking/history", "/api/backend/v1/transport/ev/map",
    "/api/backend/v1/admin/api-keys", "/api/backend/v1/dashboard/%62ootstrap"]) {
    expect(proxy(new NextRequest(origin + path)).status).toBe(404);
  }
  for (const method of ["HEAD", "OPTIONS", "POST"]) {
    expect(proxy(new NextRequest(origin + "/api/backend/" + bootstrap, { method })).status).toBe(404);
  }
  expect(proxy(new NextRequest(origin + "/api/backend/health")).status).toBe(200);
});
