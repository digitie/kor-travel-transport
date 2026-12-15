import { pbkdf2Sync, randomBytes } from "node:crypto";
import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { POST } from "./route";

function request(body: object) { return new NextRequest("http://transport.test/api/auth/login", { method: "POST", headers: { origin: "http://transport.test", "content-type": "application/json" }, body: JSON.stringify(body) }); }

beforeEach(() => {
  vi.stubEnv("TRANSPORT_UI_USER", "admin");
  vi.stubEnv("TRANSPORT_UI_PASSWORD", "correct");
  vi.stubEnv("TRANSPORT_UI_SESSION_SECRET", "s".repeat(32));
  vi.stubEnv("TRANSPORT_UI_PUBLIC_ORIGINS", undefined);
  vi.stubEnv("TRANSPORT_UI_PUBLIC_ORIGIN", "http://transport.test");
});
afterEach(() => vi.unstubAllEnvs());

describe("POST /api/auth/login", () => {
  it("origin, credentials, local redirect, HttpOnly session을 함께 확인한다", async () => {
    const response = await POST(request({ username: "admin", password: "correct", next: "https://bad.example" }));
    expect(response.status).toBe(200); expect((await response.json()).next).toBe("/");
    expect(response.headers.get("set-cookie")).toContain("HttpOnly");
  });
  it("다른 origin과 잘못된 암호를 거부한다", async () => {
    expect((await POST(new NextRequest("http://transport.test/api/auth/login", { method: "POST", headers: { origin: "https://bad.example", "content-type": "application/json" }, body: "{}" }))).status).toBe(403);
    expect((await POST(request({ username: "admin", password: "wrong" }))).status).toBe(401);
  });
  it("공용 해시 설정에서는 원래 암호와 올바른 관리자 이름만 허용한다", async () => {
    const salt = randomBytes(16);
    const input = randomBytes(24).toString("base64url");
    const digest = pbkdf2Sync(input, salt, 100_000, 32, "sha256");
    const encoded = ["pbkdf2_sha256", 100_000, salt.toString("base64url"), digest.toString("base64url")].join("$");
    vi.stubEnv("TRANSPORT_UI_PASSWORD", encoded);
    const response = await POST(request({ username: "admin", password: input }));
    expect(response.status).toBe(200);
    expect(response.headers.get("set-cookie")).toContain("HttpOnly");
    expect((await POST(request({ username: "other", password: input }))).status).toBe(401);
    expect((await POST(request({ username: "admin", password: encoded }))).status).toBe(401);
  });
  it("잘못된 해시를 평문으로 대조하지 않고 세션을 발급하지 않는다", async () => {
    const invalid = "pbkdf2_sha256$invalid";
    vi.stubEnv("TRANSPORT_UI_PASSWORD", invalid);
    const response = await POST(request({ username: "admin", password: invalid }));
    expect(response.status).toBe(401);
    expect(response.headers.has("set-cookie")).toBe(false);
  });
});
