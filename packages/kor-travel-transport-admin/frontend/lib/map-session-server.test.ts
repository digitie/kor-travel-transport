import { NextRequest } from "next/server";
import { afterEach, expect, it, vi } from "vitest";
import { mapCookie, proxyMapAuth, verifyFuelSession } from "./map-session-server";
import { GET as places } from "@/app/api/public/fuel/[...path]/route";
import { GET as stations } from "@/app/api/public/ev/[...path]/route";

const session = "__Host-kt-fuel=synthetic-session-12345678";
const target = "https://fuel.digitie.mywire.org";
const request = (origin = target, cookie = session) => new NextRequest(target + "/map-auth/fuel/start", {
  method: "POST", body: "{}", headers: { origin, cookie, "content-type": "application/json", authorization: "Bearer unused" },
});
afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs(); });

it("다른 서비스와 중복된 쿠키를 받지 않는다", () => {
  expect(mapCookie(request(), "ev")).toBeUndefined();
  expect(mapCookie(request(target, session + "; " + session), "fuel")).toBeUndefined();
  expect(mapCookie(request(target, session + "; admin=other"), "fuel")).toBe(session);
});

it("다른 출처·앱·메서드·내부 확인 경로로는 인증할 수 없다", async () => {
  vi.stubEnv("TRANSPORT_UI_MODE", "fuel");
  const fetcher = vi.fn();
  vi.stubGlobal("fetch", fetcher);
  expect((await proxyMapAuth(request("https://invalid.example"), "fuel", "start")).status).toBe(403);
  expect((await proxyMapAuth(request(), "ev", "start")).status).toBe(404);
  expect((await proxyMapAuth(request(), "fuel", "session")).status).toBe(405);
  expect((await proxyMapAuth(request(), "fuel", "check")).status).toBe(404);
  expect(fetcher).not.toHaveBeenCalled();
});

it("웹 교환은 해당 쿠키만 설정하고 본문에서 토큰과 다른 정보를 뺀다", async () => {
  vi.stubEnv("TRANSPORT_UI_MODE", "fuel");
  const upstream = Response.json({ authenticated: true, remember_me: false, token: "unused" });
  upstream.headers.append("set-cookie", session + "; Path=/; Secure; HttpOnly; SameSite=Lax");
  upstream.headers.append("set-cookie", "admin=unrelated");
  const fetcher = vi.fn().mockResolvedValue(upstream);
  vi.stubGlobal("fetch", fetcher);
  const response = await proxyMapAuth(request(target, session + "; admin=other"), "fuel", "exchange");
  expect(response.status).toBe(200);
  expect(await response.json()).toEqual({ authenticated: true, remember_me: false });
  expect(response.headers.getSetCookie()).toEqual([session + "; Path=/; Secure; HttpOnly; SameSite=Lax"]);
  const [url, init] = fetcher.mock.calls[0];
  expect(url).toBe("https://pinvi-api.digitie.mywire.org/map-auth/fuel/exchange");
  expect(init.headers.has("authorization")).toBe(false);
  expect(init.headers.get("cookie")).toBe(session);
});

it("로그인 전 지도와 충전소 상세·유가 갱신을 거부하고 검증 서버 장애 때도 차단한다", async () => {
  const req = new NextRequest(target);
  const fetcher = vi.fn();
  vi.stubGlobal("fetch", fetcher);
  vi.stubEnv("TRANSPORT_UI_MODE", "fuel");
  expect((await places(req, { params: Promise.resolve({ path: ["places"] }) })).status).toBe(401);
  expect((await verifyFuelSession(req))?.status).toBe(401);
  vi.stubEnv("TRANSPORT_UI_MODE", "ev");
  expect((await stations(req, { params: Promise.resolve({ path: ["stations","A01"] }) })).status).toBe(401);
  expect(fetcher).not.toHaveBeenCalled();
  fetcher.mockRejectedValue(new Error("offline"));
  expect((await verifyFuelSession(new NextRequest(target, {headers:{cookie:session}})))?.status).toBe(503);
});

it("Fuel Android의 갱신은 세션 검증에만 Bearer를 보내고 혼합 인증은 거부한다", async () => {
  const token = "Bearer " + "a".repeat(43);
  const fetcher = vi.fn().mockResolvedValue(new Response(null, {status:204}));
  vi.stubGlobal("fetch",fetcher);
  const mobile = new NextRequest(target, {headers:{authorization:token}});
  expect(await verifyFuelSession(mobile)).toBeNull();
  expect(fetcher.mock.calls[0][1].headers.get("authorization")).toBe(token);
  expect(fetcher.mock.calls[0][1].headers.has("cookie")).toBe(false);
  mobile.headers.set("cookie",session);
  expect((await verifyFuelSession(mobile))?.status).toBe(401);
  expect(fetcher).toHaveBeenCalledTimes(1);
});
