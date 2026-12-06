import { NextRequest } from "next/server";
import { afterEach, expect, it, vi } from "vitest";
import { POST } from "./route";

const body = JSON.stringify({ latitude: 37.5, longitude: 127, product_code: "D047" });
const request = (payload: string, suffix = "") => new NextRequest("http://fuel.test/api/public/fuel/nearby" + suffix, {
  method: "POST", headers: { "content-type": "application/json", cookie: "local-only=1" }, body: payload,
});
afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); });

it("좌표는 POST 본문에만 전달하고 브라우저 쿠키를 전달하지 않는다", async () => {
  vi.stubEnv("TRANSPORT_UI_MODE", "fuel");
  vi.stubEnv("BACKEND_INTERNAL_URL", "http://gateway.test");
  const fetcher = vi.fn().mockResolvedValue(Response.json({ products: [] }));
  vi.stubGlobal("fetch", fetcher);
  const response = await POST(request(body));
  expect(response.status).toBe(200);
  expect(response.headers.get("cache-control")).toBe("no-store");
  const [target, options] = fetcher.mock.calls[0];
  expect(String(target)).toBe("http://gateway.test/v1/transport/fuel/nearby");
  expect(options).toMatchObject({ method: "POST", body, credentials: "omit" });
  expect(new Headers(options.headers).has("cookie")).toBe(false);
});

it("공개 Fuel 이외의 모드, 쿼리 주소, 큰 본문은 전달하지 않는다", async () => {
  const fetcher = vi.fn();
  vi.stubGlobal("fetch", fetcher);
  vi.stubEnv("TRANSPORT_UI_MODE", "admin");
  expect((await POST(request(body))).status).toBe(404);
  vi.stubEnv("TRANSPORT_UI_MODE", "fuel");
  expect((await POST(request(body, "?latitude=37"))).status).toBe(400);
  expect((await POST(request("x".repeat(1025)))).status).toBe(400);
  expect(fetcher).not.toHaveBeenCalled();
});
