import { NextRequest } from "next/server";

import { GET, POST } from "@/app/map-auth/parking/[action]/route";

const origin = "https://pr.digitie.mywire.org";
const base = "http://127.0.0.1:12302/map-auth/parking/";
const cookie = "__Host-kt-parking=" + "a".repeat(43);
const upstream = vi.fn<(url: string, init: RequestInit) => Promise<Response>>();

function auth(action: string, headers: Record<string, string>, method = "POST", query = "", body = "{}") {
  const request = new NextRequest(origin + "/map-auth/parking/" + action + query, {
    method, headers: { "content-type": "application/json", ...headers },
    body: method === "POST" ? body : undefined,
  });
  return (method === "GET" ? GET : POST)(request, { params: Promise.resolve({ action }) });
}

beforeEach(() => {
  upstream.mockReset();
  vi.stubGlobal("fetch", upstream);
  vi.stubEnv("BACKEND_INTERNAL_URL", "http://127.0.0.1:12302");
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

test("공개 인증 경로는 네 동작만 허용하고 다른 출처·잘못된 인증을 중계하지 않는다", async () => {
  expect((await auth("check", { cookie }, "GET")).status).toBe(404);
  expect((await auth("session", { cookie }, "GET", "?share=1")).status).toBe(404);
  expect((await auth("start", {})).status).toBe(403);
  expect((await auth("start", { origin: "https://fuel.digitie.mywire.org" })).status).toBe(403);
  expect((await auth("start", { origin, authorization: "Bearer test" })).status).toBe(403);
  expect((await auth("exchange", { origin }, "POST", "", "x".repeat(2049))).status).toBe(400);
  expect((await auth("session", { cookie: cookie.replace("parking", "ev") }, "GET")).status).toBe(401);
  expect((await auth("logout", { origin, cookie: cookie + "; " + cookie })).status).toBe(401);
  expect(upstream).not.toHaveBeenCalled();
});

test("세션은 check 204 이후 조회하고, 원래 Origin과 주차 쿠키 외에는 전달하지 않는다", async () => {
  const data = { authenticated: true, remember_me: false };
  upstream.mockResolvedValueOnce(new Response(null, { status: 204 }))
    .mockResolvedValueOnce(Response.json({ ...data, token: "hidden" }));
  const result = await auth("session", {
    origin, cookie: "other=1; " + cookie, "x-forwarded-host": "invalid", "x-transport-read-proof": "fake",
  }, "GET");
  expect(await result.json()).toEqual(data);
  expect(result.headers.get("cache-control")).toBe("no-store");
  expect(upstream.mock.calls.map(([url]) => url)).toEqual([base + "check", base + "session"]);
  for (const [, init] of upstream.mock.calls) {
    expect(Object.fromEntries(new Headers(init.headers))).toEqual({ origin, cookie });
    expect(init).toMatchObject({ method: "GET", redirect: "error", cache: "no-store" });
  }
});

test("로그인 시작·교환·로그아웃은 주차 쿠키와 허용된 본문만 반환한다", async () => {
  const authorize_url = "https://accounts.google.com/o/oauth2/v2/auth";
  const data = { authenticated: true, remember_me: true };
  const issued = cookie + "; Path=/; Secure; HttpOnly; SameSite=Lax";
  const cleared = "__Host-kt-parking=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Lax";
  upstream.mockResolvedValueOnce(Response.json({ authorize_url, extra: true }))
    .mockResolvedValueOnce(Response.json({ ...data, token: "hidden" },
      { headers: [["set-cookie", "other=1"], ["set-cookie", issued]] }))
    .mockResolvedValueOnce(new Response(null, { status: 204, headers: { "set-cookie": cleared } }));
  expect(await (await auth("start", { origin })).json()).toEqual({ authorize_url });
  const exchange = await auth("exchange", { origin });
  expect(await exchange.json()).toEqual(data);
  expect(exchange.headers.getSetCookie()).toEqual([issued]);
  const logout = await auth("logout", { origin, cookie });
  expect(logout.status).toBe(204);
  expect(logout.headers.getSetCookie()).toEqual([cleared]);
  expect(upstream.mock.calls.map(([url]) => url)).toEqual([base + "start", base + "exchange", base + "logout"]);
});
