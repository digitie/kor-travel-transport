import { afterEach, expect, test, vi } from "vitest";
import { discardAdminView } from "./admin-logout";
import { checkOpsAction, pollOps, readOps, submitOpsAction } from "./ops-console-client";

vi.mock("./admin-logout", () => ({ discardAdminView: vi.fn() }));

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

test.each(["calls/c_1", "logs?source=request", "timeline/request", "live/events?subs=log.tail"])(
  "토큰 거부로 숨긴 404에서 보호 화면을 폐기한다 (%s)", async path => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({ detail: "missing" }, { status: 404 })));
    await expect(readOps(path)).rejects.toThrow("404");
    expect(discardAdminView).toHaveBeenCalledOnce();
  },
);

test("조회 권한을 잃으면 화면을 폐기하고 없는 호출은 조회 오류만 표시한다", async () => {
  vi.stubGlobal("fetch", vi.fn()
    .mockResolvedValueOnce(Response.json({ code: "CALL_NOT_FOUND" }, { status: 404 }))
    .mockResolvedValueOnce(Response.json({ code: "OPS_UNAVAILABLE" }, { status: 404 })));
  await expect(readOps("calls/c_1")).rejects.toThrow("CALL_NOT_FOUND");
  expect(discardAdminView).not.toHaveBeenCalled();
  await expect(readOps("calls/inbound")).rejects.toThrow("OPS_UNAVAILABLE");
  expect(discardAdminView).toHaveBeenCalledOnce();
});

test("취소된 조회와 보호 화면 밖의 404는 현재 화면을 폐기하지 않는다", async () => {
  vi.stubGlobal("fetch", vi.fn().mockImplementation(() => Response.json({}, { status: 404 })));
  await expect(readOps("calls/inbound", AbortSignal.abort())).rejects.toThrow("404");
  await expect(readOps("failures/missing")).rejects.toThrow("404");
  expect(discardAdminView).not.toHaveBeenCalled();
});

test("처리 중인 동작은 같은 키로 확인하고 실제 차단과 구별한다", async () => {
  const calls = vi.fn()
    .mockResolvedValueOnce(Response.json({ code: "IDEMPOTENCY_IN_PROGRESS", result: "blocked" }, { status: 409 }))
    .mockResolvedValueOnce(Response.json({ code: "IDEMPOTENCY_KEY_MISMATCH", result: "blocked" }, { status: 409 }));
  vi.stubGlobal("fetch", calls);
  const target = { kind: "job", id: "transport:refresh" };
  const intent = { actionId: "same-key", target, action: "job.launch", dry_run: false };
  expect(await submitOpsAction(intent)).toMatchObject({ result: "unknown", reason_code: "IDEMPOTENCY_IN_PROGRESS" });
  const [url, init] = calls.mock.calls[0];
  expect(url).toBe("/api/ops/actions");
  expect(new Headers(init.headers).get("idempotency-key")).toBe(intent.actionId);
  expect(JSON.parse(init.body)).toEqual({ action: intent.action, target: { kind: "job", id: "refresh" }, dry_run: false });
  expect(await checkOpsAction(intent.actionId)).toMatchObject({ result: "blocked", reason_code: "IDEMPOTENCY_KEY_MISMATCH" });
  expect(calls.mock.calls[1][0]).toBe("/api/ops/actions/same-key");
});

test("BFF의 거부는 확정하고 서버 장애는 미확정으로 남긴다", async () => {
  vi.stubGlobal("fetch", vi.fn()
    .mockResolvedValueOnce(Response.json({ code: "DENIED" }, { status: 403 }))
    .mockResolvedValueOnce(Response.json({ result: "blocked" }, { status: 503 })));
  expect(await checkOpsAction("key")).toMatchObject({ result: "rejected", reason_code: "DENIED" });
  await expect(checkOpsAction("key")).rejects.toThrow();
});

test("실시간 폴링은 중단 신호와 권한 거부 상태를 보존한다", async () => {
  const signal = new AbortController().signal;
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({}, { status: 403 })));
  await expect(pollOps("sub+/=", signal)).rejects.toMatchObject({ status: 403 });
  expect(fetch).toHaveBeenCalledWith("/api/ops/live/events?subs=sub%2B%2F%3D", { signal, cache: "no-store" });
});
