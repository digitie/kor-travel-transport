import { NextRequest } from "next/server";
import { afterEach, expect, it, vi } from "vitest";
import { proxyMyCar } from "./my-car-server";

const session = "__Host-kt-fuel=synthetic-session-12345678";
const target = "https://fuel.digitie.mywire.org";
const car = "cars/00000000-0000-4000-8000-000000000001";
const request = (method: string, { origin = target, cookie = session + "; admin=other", search = "" } = {}) => new NextRequest(target + "/api/my-car" + search, {
  method, headers: { ...(origin ? { origin } : {}), cookie, "content-type": "application/json", authorization: "Bearer unused" },
  ...(method === "POST" || method === "PATCH" ? { body: "{}" } : {}),
});
afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs(); });

it("관리 화면, 쿠키 없음, 다른 출처, 모르는 경로는 모두 404다", async () => {
  const fetcher = vi.fn();
  vi.stubGlobal("fetch", fetcher);
  expect((await proxyMyCar(request("GET"), "")).status).toBe(404);
  vi.stubEnv("TRANSPORT_UI_MODE", "fuel");
  for (const [req, path] of [
    [request("GET", { cookie: "" }), ""], [request("DELETE", { origin: "" }), ""], [request("POST", { origin: "https://invalid.example" }), "connect"],
    [request("GET", { origin: "https://invalid.example" }), ""], [request("GET", { search: "?a=1" }), ""],
    [request("GET"), "connect"], [request("POST"), "callback"], [request("PATCH"), "cars/../connect"], [request("POST"), ""],
  ] as const) expect((await proxyMyCar(req, path)).status).toBe(404);
  expect(fetcher).not.toHaveBeenCalled();
});

it("자기 서비스의 쿠키만 보내고 상태와 다시 시도할 때를 그대로 전한다", async () => {
  vi.stubEnv("TRANSPORT_UI_MODE", "fuel");
  const fetcher = vi.fn().mockResolvedValueOnce(Response.json({ state: "none" }))
    .mockResolvedValueOnce(Response.json({ detail: "숨길 말" }, { status: 429, headers: { "retry-after": "60" } }))
    .mockResolvedValueOnce(Response.json({ revoked: true })).mockRejectedValueOnce(new Error("연결 실패"));
  vi.stubGlobal("fetch", fetcher);
  expect(await (await proxyMyCar(request("PATCH"), car)).json()).toEqual({ state: "none" });
  const [url, init] = fetcher.mock.calls[0];
  expect(url).toBe("http://127.0.0.1:12302/v1/my-car/fuel/" + car);
  expect(init).toMatchObject({ method: "PATCH", redirect: "error", cache: "no-store" });
  expect(init.headers.get("cookie")).toBe(session);
  expect(init.headers.get("origin")).toBe(target);
  expect(init.headers.has("authorization")).toBe(false);
  const limited = await proxyMyCar(request("POST"), "refresh");
  expect([limited.status, limited.headers.get("retry-after"), await limited.text()]).toEqual([429, "60", ""]);
  const ended = await proxyMyCar(request("DELETE"), "");
  expect([ended.headers.get("cache-control"), await ended.json()]).toEqual(["no-store", { revoked: true }]);
  expect((await proxyMyCar(request("GET", { origin: "" }), "")).status).toBe(503);
});
