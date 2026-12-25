import { afterEach, expect, test, vi } from "vitest";
import { errorRequestId, transportGet } from "./journey";
import { loadPublicEv } from "./public-ev";
import { publicFuelGet, refreshPublicFuel } from "./public-fuel";
import { readMappings } from "./rail-station-mappings";

afterEach(() => vi.unstubAllGlobals());

const inHeader = () => new Response("{}", { status: 500, headers: { "x-request-id": "req-header" } });
const inBody = (status = 500) => Response.json({ detail: "실패", request_id: "req-body" }, { status });
const signal = new AbortController().signal;

test.each([
  ["관리 조회", () => transportGet("x")],
  ["역 매핑", () => readMappings(signal)],
  ["공개 유가", () => publicFuelGet("stations")],
] as const)("%s 오류는 머리말이나 본문의 요청 번호를 담는다", async (_, call) => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(inHeader()).mockResolvedValueOnce(inBody()));
  await expect(call()).rejects.toMatchObject({ requestId: "req-header" });
  await expect(call()).rejects.toMatchObject({ requestId: "req-body" });
});

test.each([429, 500])("전기차 조회 오류 %s도 요청 번호를 담는다", async (status) => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(new Response(null, { status, headers: { "x-request-id": "req-ev" } })));
  await expect(loadPublicEv("map")).rejects.toMatchObject({ requestId: "req-ev" });
});

test("오래 걸려 본문으로 온 유가 갱신 실패도 요청 번호를 담는다", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(Response.json({ error_status: 503, request_id: "req-stream" })));
  await expect(refreshPublicFuel({ station_id: 1 })).rejects.toMatchObject({ status: 503, requestId: "req-stream" });
});

test("요청 번호가 없으면 비워 둔다", () => {
  expect(errorRequestId(new Response(null, { headers: { "x-request-id": "" } }), { request_id: 3 })).toBeUndefined();
});
