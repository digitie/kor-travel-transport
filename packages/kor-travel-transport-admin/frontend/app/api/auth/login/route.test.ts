import { pbkdf2Sync, randomBytes } from "node:crypto";
import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const origin = "http://transport.test";
const correct = { username: "admin", password: "correct" };
const wrong = { username: "admin", password: "wrong" };
let POST: typeof import("./route").POST;

function request(body: object, client?: string) {
  return new NextRequest(`${origin}/api/auth/login`, {
    method: "POST", body: JSON.stringify(body),
    headers: { origin, "content-type": "application/json", ...(client ? { "x-forwarded-for": client } : {}) },
  });
}

function hashed(password: string, iterations = 100_000) {
  const salt = randomBytes(16);
  return ["pbkdf2_sha256", iterations, salt.toString("base64url"), pbkdf2Sync(password, salt, iterations, 32, "sha256").toString("base64url")].join("$");
}

beforeEach(async () => {
  vi.stubEnv("TRANSPORT_UI_USER", "admin");
  vi.stubEnv("TRANSPORT_UI_PASSWORD", "correct");
  vi.stubEnv("TRANSPORT_UI_PASSWORD_DB", undefined);
  vi.stubEnv("TRANSPORT_UI_SESSION_SECRET", "s".repeat(32));
  vi.stubEnv("TRANSPORT_UI_PUBLIC_ORIGINS", undefined);
  vi.stubEnv("TRANSPORT_UI_PUBLIC_ORIGIN", origin);
  vi.stubEnv("TRANSPORT_UI_TRUSTED_PROXY_HOPS", undefined);
  vi.stubEnv("TRANSPORT_UI_TRUST_PROXY", undefined);
  // 실패 횟수를 세는 저장소는 만들 때의 시계를 쓰므로 모듈보다 먼저 바꾼다.
  vi.useFakeTimers({ toFake: ["Date"] });
  // 기록 상한은 모듈마다, 실패 횟수는 프로세스마다 센다. 시험마다 새로 시작한다.
  vi.resetModules();
  const root = globalThis as unknown as Record<symbol, Map<string, unknown> | undefined>;
  for (const scope of ["client", "shared"]) root[Symbol.for(`kor-travel.admin-login-limit:kor-travel-transport-admin-ui:${scope}`)]?.clear();
  ({ POST } = await import("./route"));
});
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllEnvs(); vi.unstubAllGlobals(); });

describe("POST /api/auth/login", () => {
  it("맞으면 화면 안의 경로와 HttpOnly 세션을 준다", async () => {
    const response = await POST(request({ ...correct, next: "https://bad.example" }));
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ ok: true, next: "/" });
    expect(response.headers.get("set-cookie")).toMatch(/^kor_travel_transport_admin_session=.+HttpOnly; SameSite=Strict/);
  });
  it.each([undefined, "", "0", "false", "typo"])("프록시 설정이 %s면 주소를 바꿔 가며 틀려도 스무 번 뒤에 막고 1분 뒤에 푼다", async value => {
    vi.stubEnv("TRANSPORT_UI_TRUSTED_PROXY_HOPS", value);
    for (let index = 0; index < 20; index += 1) expect((await POST(request(wrong, `192.0.2.${index}`))).status).toBe(401);
    const blocked = await POST(request(wrong, "192.0.2.99"));
    expect([blocked.status, blocked.headers.get("retry-after")]).toEqual([429, "60"]);
    expect((await POST(request(correct))).status).toBe(429);
    vi.setSystemTime(Date.now() + 60_000);
    expect((await POST(request(correct))).status).toBe(200);
  });
  it("프록시를 믿으면 주소마다 다섯 번까지 받고, 겹친 요청은 해시를 계산하지 않는다", async () => {
    vi.stubEnv("TRANSPORT_UI_TRUST_PROXY", "true");
    vi.stubEnv("TRANSPORT_UI_PASSWORD", hashed("correct"));
    const derive = vi.spyOn(crypto.subtle, "deriveBits");
    const burst = await Promise.all(Array.from({ length: 5 }, () => POST(request(wrong, "192.0.2.1"))));
    expect(burst.map(response => response.status).sort()).toEqual([401, 429, 429, 429, 429]);
    for (let index = 0; index < 4; index += 1) expect((await POST(request(wrong, "192.0.2.1"))).status).toBe(401);
    expect((await POST(request(correct, "192.0.2.1"))).status).toBe(429);
    expect(derive).toHaveBeenCalledTimes(5);
    expect((await POST(request(correct, "192.0.2.2"))).status).toBe(200);
  });
  it("다른 출처, 잘못된 본문, 너무 큰 본문은 비밀번호를 보지 않고 거절하고 실패로 세지 않는다", async () => {
    const other = request(correct);
    other.headers.set("origin", "https://bad.example");
    expect((await POST(other)).status).toBe(403);
    const broken = () => new NextRequest(`${origin}/api/auth/login`, { method: "POST", headers: { origin }, body: "{" });
    for (let index = 0; index < 21; index += 1) expect((await POST(broken())).status).toBe(400);
    expect((await POST(request({ ...correct, padding: "x".repeat(20_000) }))).status).toBe(413);
    expect((await POST(request(correct))).status).toBe(200);
  });
  it("결과를 기록하되 비밀번호와 모르는 아이디는 남기지 않고, 기록 오류로 로그인을 막지 않는다", async () => {
    vi.stubEnv("TRANSPORT_ADMIN_WRITE_TOKEN", "t".repeat(40));
    vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const fetchMock = vi.fn(async () => new Response("{}", { status: 503 }));
    vi.stubGlobal("fetch", fetchMock);
    expect((await POST(request({ username: "s3cret-typed-in-id", password: "wrong" }))).status).toBe(401);
    expect((await POST(request(wrong))).status).toBe(401);
    expect((await POST(request(correct))).status).toBe(200);
    const bodies = fetchMock.mock.calls.map(call => JSON.parse(String((call as unknown as [URL, RequestInit])[1].body)));
    expect(bodies).toEqual([
      { type: "login", outcome: "failure", username: "다른 아이디", reason: "invalid_credentials", client: null },
      { type: "login", outcome: "failure", username: "admin", reason: "invalid_credentials", client: null },
      { type: "login", outcome: "success", username: "admin", reason: null, client: null },
    ]);
  });
  it("해시로 설정하면 원래 비밀번호와 맞는 아이디만 받고 해시 글자는 받지 않는다", async () => {
    const encoded = hashed("correct");
    vi.stubEnv("TRANSPORT_UI_PASSWORD", encoded);
    expect((await POST(request(correct))).status).toBe(200);
    expect((await POST(request({ ...correct, username: "other" }))).status).toBe(401);
    expect((await POST(request({ ...correct, password: encoded }))).status).toBe(401);
  });
  it.each(["", "pbkdf2_sha256$invalid", hashed("correct", 1000).replace("$1000$", "$2000001$")])("비밀번호 설정이 없거나 읽을 수 없으면 503이다(%#)", async value => {
    vi.stubEnv("TRANSPORT_UI_PASSWORD", value);
    const response = await POST(request({ ...correct, password: value || "correct" }));
    expect(response.status).toBe(503);
    expect(response.headers.has("set-cookie")).toBe(false);
  });
});
