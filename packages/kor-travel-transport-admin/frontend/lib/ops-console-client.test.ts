import { afterEach, expect, test, vi } from "vitest";
import { discardAdminView } from "./admin-logout";
import { readOps } from "./ops-console-client";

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
