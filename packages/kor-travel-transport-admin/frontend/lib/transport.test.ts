import { describe, expect, it } from "vitest";

import { isAllowedTransportPath } from "./transport";

describe("isAllowedTransportPath", () => {
  it("수집 상태와 공개 교통 조회 API만 허용한다", () => {
    expect(isAllowedTransportPath(["transport", "collector-status"])).toBe(true);
    expect(isAllowedTransportPath(["transport", "bus", "terminals"])).toBe(true);
    expect(isAllowedTransportPath(["transport", "bus", "timetable"])).toBe(true);
    expect(isAllowedTransportPath(["transport", "rail", "timetables"])).toBe(true);
    expect(isAllowedTransportPath(["transport", "rail", "collect"])).toBe(false);
    expect(isAllowedTransportPath(["admin", "backups"])).toBe(false);
  });
  it("가격 이력은 정확한 양수 주유소 ID의 읽기 경로만 허용한다", () => {
    expect(isAllowedTransportPath(["transport", "fuel", "stations", "12", "price-history"])).toBe(true);
    for (const id of ["0", "-1", "01", "12/collect", "1e2"]) expect(isAllowedTransportPath(["transport", "fuel", "stations", id, "price-history"])).toBe(false);
    expect(isAllowedTransportPath(["transport", "fuel", "stations", "12", "collect"])).toBe(false);
    expect(isAllowedTransportPath(["transport", "fuel", "stations", "12", "price-history", "extra"])).toBe(false);
  });
  it("전기차 충전소 목록만 중계하고 서비스 공급 및 쓰기 경로는 차단한다", () => {
    expect(isAllowedTransportPath(["transport", "ev", "stations"])).toBe(true);
    expect(isAllowedTransportPath(["service", "exports", "ev-stations"])).toBe(false);
    expect(isAllowedTransportPath(["transport", "ev", "stations", "collect"])).toBe(false);
  });
  it("일반 주차장 목록·상세의 정확한 읽기 경로만 허용한다", () => {
    expect(isAllowedTransportPath(["transport", "parking-lots"])).toBe(true);
    expect(isAllowedTransportPath(["transport", "parking-lots", "12"])).toBe(true);
    for (const id of ["0", "-1", "01", "collect", "export", "1/collect", "1e2"]) {
      expect(isAllowedTransportPath(["transport", "parking-lots", id])).toBe(false);
    }
    expect(isAllowedTransportPath(["transport", "parking-lots", "12", "raw"])).toBe(false);
  });
});
