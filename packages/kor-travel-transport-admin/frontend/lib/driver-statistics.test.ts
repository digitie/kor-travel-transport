import { describe, expect, it } from "vitest";
import { highwaySpeedReport, currentSpeeds, fuelDrivingCosts } from "./driver-statistics";
import { serviceInstant } from "./journey";
import { nearestPlaces } from "./nearby";

describe("운전자 통계와 예정 시각", () => {
  it("구간 중복·노후·미래·결측 속도를 제외하며 실제 정지는 남긴다", () => {
    const now = Date.parse("2026-10-24T01:00:00Z");
    const row = (id: string, speed: number | null, age: number) => ({ identity_key: id, speed, observed_at: new Date(now - age * 60_000).toISOString(), route_no: "1" });
    const stats = currentSpeeds([row("a", 100, 3), row("a", 0, 1), row("b", 40, 1), row("c", 80, 1), row("old", 30, 16), row("null", null, 1), row("future", 20, -1)], now);
    expect(stats.rows).toHaveLength(3); expect(stats.stopped).toBe(1); expect(stats.mean).toBe(40);
    expect(stats.median).toBe(40); expect(stats.slowRatio).toBeCloseTo(200 / 3); expect(stats.excluded).toBe(3);
    expect(currentSpeeds([], now).mean).toBeNull();
  });
  it("연료 비용은 입력 가정으로 계산하고 잘못된 연비를 0원으로 만들지 않는다", () => {
    const metrics = { average_price: 1700, minimum_price: 1600, maximum_price: 1800 };
    expect(fuelDrivingCosts(metrics, 50, 10)).toMatchObject({ averageFill: 85000, minimumFill: 80000, maximumFill: 90000, saving: 5000, costPer100Km: 17000 });
    expect(fuelDrivingCosts(metrics, 0, 0)).toMatchObject({ averageFill: null, costPer100Km: null });
  });
  it("TAGO 당일·익일과 잘못된 달력 날짜를 구분한다", () => {
    expect(serviceInstant("202610250030", "2026-10-24")).toBe(Date.parse("2026-10-25T00:30:00+09:00"));
    expect(serviceInstant("2430", "2026-10-24")).toBe(Date.parse("2026-10-25T00:30:00+09:00"));
    expect(serviceInstant("202602300930", "2026-10-24")).toBeNull();
    expect(serviceInstant("1260", "2026-10-24")).toBeNull();
  });
  it("현재 위치에서 실제 좌표가 있는 장소만 거리 순으로 정렬한다", () => {
    const position = { longitude: 127, latitude: 37, accuracy: 10 };
    const rows = nearestPlaces([{ id: 1, longitude: 128, latitude: 37 }, { id: 2, longitude: null, latitude: null }, { id: 3, longitude: 127, latitude: 37.01 }], position);
    expect(rows.map((row) => row.place.id)).toEqual([3, 1]);
    expect(rows[0].distance).toBeCloseTo(1.112, 2);
  });
});

describe("고속도로 지연 관측", () => {
  const now = Date.parse("2026-12-30T12:36:00+09:00");
  const row = (id: string, speed: number | null, minutes: number) => ({
    identity_key: id, route_no: "0010", speed,
    observed_at: new Date(now - minutes * 60_000).toISOString(),
  });
  it("원천이 한 시간 멈춰도 마지막 회차만 별도 표시한다", () => {
    const first = row("a", 0, 62);
    const report = highwaySpeedReport([first, row("b", 60, 62), row("c", 120, 67), row("d", null, 62), row("a", 30, -1)], now);
    expect(report).toMatchObject({ delayedAt: first.observed_at, mean: 30, stopped: 1, excluded: 1 });
  });
  it("15분 경계와 새 관측, 결측, 빈 응답, 하루 지난 자료를 구분한다", () => {
    expect(highwaySpeedReport([row("a", 15, 15), row("b", 80, 16)], now)).toMatchObject({ delayedAt: null, mean: 15 });
    expect(highwaySpeedReport([row("a", null, 16), row("a", 80, 21)], now).mean).toBeNull();
    for (const rows of [[], [row("a", 70, 1441)], [row("a", 75, -3)]]) {
      expect(highwaySpeedReport(rows, now)).toMatchObject({ delayedAt: null, mean: null });
    }
  });
});
