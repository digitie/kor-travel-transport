// SPDX-License-Identifier: GPL-3.0-or-later
import { NextRequest } from "next/server";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { createSessionValue } from "@/lib/session";
import { DELETE, GET, PATCH, POST } from "./route";

const id = "e6261f4f-80cb-40cb-905a-c5b3dc98e014";
const origin = "https://admin.example.org";
const upstream = vi.fn();
const ctx = (...path: string[]) => ({ params: Promise.resolve({ path }) });

beforeEach(() => {
  vi.stubEnv("TRANSPORT_UI_PASSWORD", "password");
  vi.stubEnv("TRANSPORT_UI_SESSION_SECRET", "s".repeat(32));
  vi.stubEnv("TRANSPORT_UI_PUBLIC_ORIGIN", origin);
  vi.stubEnv("TRANSPORT_ADMIN_WRITE_TOKEN", "t".repeat(40));
  vi.stubGlobal("fetch", upstream.mockReset().mockImplementation(async () => Response.json({})));
});
afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); });

async function request(method: string, site = origin) {
  const cookie = await createSessionValue("admin");
  const data = method === "PATCH" || method === "POST";
  return new NextRequest(origin + "/api/admin/api-keys", {
    method, headers: {
      origin: site, cookie: `kor_travel_transport_admin_session=${cookie}`,
      "x-transport-admin-roles": "forged", "x-ktt-api-key": "foreign", "content-type": "application/json",
    },
    body: data ? JSON.stringify({ per_day: 12 }) : undefined,
  });
}

it("세션·Origin·허용한 작업만 받아 관리자 API에 연결한다", async () => {
  expect((await GET(new NextRequest(origin), ctx())).status).toBe(401);
  expect((await GET(await request("GET"), ctx("..", "usage"))).status).toBe(404);
  expect((await PATCH(await request("PATCH"), ctx(id, "usage"))).status).toBe(404);
  expect((await POST(await request("POST", "https://other.example"), ctx())).status).toBe(403);
  expect((await DELETE(await request("DELETE", "https://other.example"), ctx(id))).status).toBe(403);
  expect(upstream).not.toHaveBeenCalled();
});

it("발급·한도·폐기·사용량은 서버가 만든 헤더로만 전달하고 응답을 저장하지 않는다", async () => {
  for (const [method, handler, parts] of [
    ["GET", GET, []], ["POST", POST, []], ["GET", GET, [id, "usage"]],
    ["PATCH", PATCH, [id]], ["DELETE", DELETE, [id]],
  ] as const) {
    const response = await handler(await request(method), ctx(...parts));
    expect(response.headers.get("cache-control")).toContain("no-store");
    const [url, init] = upstream.mock.calls.at(-1)!;
    expect(new URL(url).pathname).toBe(["/v1/admin/api-keys", ...parts].join("/"));
    expect(init.method).toBe(method);
    const headers = new Headers(init.headers);
    expect(headers.get("x-transport-admin-roles")).toBe("admin,operator");
    expect(headers.has("x-ktt-api-key")).toBe(false);
    expect(headers.has("cookie")).toBe(false);
  }
});
