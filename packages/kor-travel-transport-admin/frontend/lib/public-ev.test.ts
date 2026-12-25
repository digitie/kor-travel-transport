import { afterEach, expect, test, vi } from "vitest";
import {
  byDistance, changedAt, countsText, isMissing, itemOf, loadPublicEv, mapPath, publicEvError, readDetail, readMap, searchPath, speedMix, stationFromQuery, statusNote, waitingText,
  type EvItem,
} from "./public-ev";
import { transientRetryDelay } from "./place-retry";

const now = Date.parse("2026-12-21T10:20:00Z");
const item: EvItem = { station_id: "A01", name: "시청", address: null, longitude: 126.978, latitude: 37.5665, speed: "rapid", max_kw: 200, available: 2, total: 5 };
const view = { west: 126.9, south: 37.5, east: 127, north: 37.6, zoom: 14.7, center: [126.95, 37.55] as [number, number] };
afterEach(() => vi.unstubAllGlobals());

test("조회 주소는 계약을 지키고, 모두 고르면 속도를 빼고, 안 고르면 묻지 않는다", () => {
  const all = new URLSearchParams(mapPath(view, ["slow", "fast", "rapid"])!.slice(4));
  expect(all.get("zoom")).toBe("14");
  expect(all.get("min_longitude")).toBe("126.90000");
  expect(all.has("speed")).toBe(false);
  expect(mapPath(view, ["slow", "rapid"])).toContain("speed=slow%2Crapid");
  expect(mapPath(view, [])).toBeNull();
  expect(mapPath(null, ["slow"])).toBeNull();
  expect(new URLSearchParams(mapPath({ ...view, zoom: 2 }, ["slow"])!.slice(4)).get("zoom")).toBe("4");
  expect(searchPath("시")).toBeNull();
  expect(searchPath("시청 & 역")).toBe("search?q=%EC%8B%9C%EC%B2%AD+%26+%EC%97%AD");
});

test("대기 상태가 30분을 넘거나 없으면 대기 수를 숨긴다", () => {
  expect(statusNote("2026-12-21T10:09:00Z", now)).toBe("대기 상태 12월 21일 오후 7:09에 받음");
  expect(statusNote("2026-12-21T09:49:59Z", now)).toContain("30분 넘게");
  expect(statusNote(null, now)).toContain("받지 못해");
  expect(waitingText(item, false)).toBe("대기 2 / 5대");
  expect(waitingText(item, true)).toBe("총 5대");
  const counts = { stations: 1200, chargers: 24, available: 13 };
  expect(countsText(counts, false)).toBe("충전소 1,200곳, 충전기 24대, 대기 13대");
  expect(countsText(counts, true)).toBe("충전소 1,200곳, 충전기 24대");
  expect(countsText({ stations: 0, chargers: 0, available: 0 }, false)).toContain("이 화면에는 없습니다");
});

test("상태가 바뀐 시각은 오늘이면 시각만 적고, 잘못된 값은 적지 않는다", () => {
  expect(changedAt("20261221141700", now)).toBe("오후 2:17");
  expect(changedAt("20261203141700", now)).toBe("12월 3일 오후 2:17");
  expect(changedAt("20251221194500", now)).toBe("12월 21일 오후 7:45");
  for (const value of [null, "", "20261399000000", "2026-12-21"]) expect(changedAt(value, now)).toBeNull();
});

test("속도별 대수, 가까운 순서, 공유 주소", () => {
  expect(speedMix([{ speed: "slow" }, { speed: "rapid" }, { speed: null }, { speed: "rapid" }])).toBe("아주 빠른 2대, 느린 1대, 알 수 없음 1대");
  const far = { ...item, station_id: "B02", latitude: 37.6 };
  const [first, second] = byDistance([far, item], [126.978, 37.5665]);
  expect([first.item.station_id, second.item.station_id]).toEqual(["A01", "B02"]);
  expect(second.meters).toBeGreaterThan(3700);
  expect(second.meters).toBeLessThan(3750);
  expect(stationFromQuery("?station=A01")).toBe("A01");
  for (const query of ["", "?station=", "?station=../x", "?station=" + "a".repeat(65)]) expect(stationFromQuery(query)).toBeUndefined();
});

test("응답을 확인하고 상세를 표식으로 바꾼다", () => {
  const charger = { id: "01", kw: 7, status: "2", updated: null, speed: "slow", kind_name: "AC완속", status_name: "충전 대기", kind: "02" };
  const detail = readDetail({ status_received_at: null, collected_at: "", generation: "", item: { ...item, operator: null, hours: null, chargers: [charger, { ...charger, id: "02", speed: "fast" }] } });
  expect(itemOf(detail)).toEqual({ ...item, speed: "fast" });
  expect(itemOf({ ...detail, item: { ...detail.item, longitude: null } })).toBeNull();
  expect(() => readMap({ status_received_at: null, counts: {}, clusters: [], items: [], nearest: [] })).toThrow();
});

test("오류를 까닭별로 나눈다", async () => {
  const fail = async (status: number, body = "{}", headers?: HeadersInit) => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(body, { status, headers })));
    return loadPublicEv("map?x=1", new AbortController().signal).catch((error: unknown) => error);
  };
  expect(isMissing(await fail(404))).toBe(true);
  expect(publicEvError(await fail(429))).toContain("몰리고");
  expect(publicEvError(await fail(503, '{"code":"EXPORT_NO_HISTORY"}'))).toContain("아직 공개된");
  expect(publicEvError(await fail(503, "준비 안 됨"))).toContain("몰리고");
  expect(publicEvError(await fail(504))).toBe("충전소 정보를 불러오지 못했습니다.");
  // 혼잡만 스스로 다시 묻고, 먼 때를 받으면 바로 알린다.
  const delay = async (...args: Parameters<typeof fail>) => transientRetryDelay(await fail(...args), () => 0);
  expect(await delay(429, "", { "retry-after": "2" })).toBe(2000);
  expect(await delay(503, "")).toBe(1000);
  expect(await delay(429, "", { "retry-after": "60" })).toBeNull();
  expect(await delay(503, '{"code":"EXPORT_NO_HISTORY"}', { "retry-after": "2" })).toBeNull();
  expect(await delay(504)).toBeNull();
});
