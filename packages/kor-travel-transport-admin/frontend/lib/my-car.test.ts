import { describe, expect, it } from "vitest";
import { basis, cardText, carFor, chargeText, chipText, lowFuel, returned, sentAt, warningText, type MyCar } from "./my-car";

const car = (value: Partial<MyCar> = {}): MyCar => ({
  id: "1", name: "초록 차", kind: "gasoline", primary: true, fuel: null, range_km: 312, range_at: null, odometer_km: null, odometer_at: null,
  battery_percent: null, battery_at: null, plug: null, charging: null, charge_at: null, warnings: null, ...value,
});
const connected = (...cars: MyCar[]) => ({ state: "connected" as const, notice: null, cars });

describe("내 차", () => {
  it("Fuel은 기름차, EV는 충전하는 차를 먼저 고르고 대표 차를 앞세운다", () => {
    const gas = car({ id: "g" }), electric = car({ id: "e", kind: "ev", primary: false }), plug = car({ id: "p", kind: "phev", primary: false });
    expect(carFor("fuel", [electric, gas])?.id).toBe("g");
    expect(carFor("ev", [gas, electric, plug])?.id).toBe("e");
    expect(carFor("ev", [gas, electric, { ...plug, primary: true }].map(item => item.id === "g" ? { ...item, primary: false } : item))?.id).toBe("p");
    expect(carFor("ev", [gas])?.id).toBe("g");
    expect(carFor("fuel", [])).toBeUndefined();
  });
  it("보낸 때를 한국 시각으로 오늘·어제·날짜로 적는다", () => {
    const now = Date.parse("2027-01-02T01:00:00Z");
    expect(sentAt("2027-01-01T23:12:00Z", now)).toBe("오늘 08:12");
    expect(sentAt("2027-01-01T10:40:00Z", now)).toBe("어제 19:40");
    expect(sentAt("2026-12-24T10:40:00Z", now)).toBe("2026년 12월 24일 19:40");
    expect(basis(null, now)).toBe("기준 시각 확인 안 됨");
  });
  it("답이 없는 값은 없음이나 정상으로 적지 않는다", () => {
    expect(warningText(null)).toBe("확인 안 됨");
    expect(warningText([])).toBe("없음");
    expect(warningText(["low_fuel", "tire_pressure"])).toBe("주유, 타이어 공기압");
    expect(chargeText(car())).toBe("확인 안 됨");
    expect(chargeText(car({ plug: "none", charging: false }))).toBe("충전기 연결 안 됨");
    expect(chargeText(car({ plug: "fast", charging: true }))).toBe("급속 충전 중");
    expect(lowFuel(car())).toBe(false);
  });
  it("지도 위 단추의 글", () => {
    expect(chipText("fuel", connected(car()))).toBe("내 차 312km");
    expect(chipText("ev", connected(car({ kind: "ev", battery_percent: 42 })))).toBe("내 차 42%");
    expect(chipText("fuel", connected(car({ range_km: null })))).toBe("내 차");
    expect(chipText("fuel", { state: "none", notice: null, cars: [] })).toBe("내 차 연결");
    expect(chipText("ev", { ...connected(car()), state: "expired" })).toBe("내 차 연결 끊김");
  });
  it("PC 카드의 글", () => {
    const now = Date.parse("2027-01-02T01:00:00Z"), at = "2027-01-01T23:12:00Z";
    const sky = car({ name: "하늘 차", kind: "ev", range_km: 168, battery_percent: 42, battery_at: at });
    expect(cardText("fuel", connected(car({ range_at: at, warnings: ["low_fuel"] })), now)).toEqual({ battery: null, warn: true, title: "주행 가능 312km", note: "초록 차, 오늘 08:12 기준" });
    expect(cardText("ev", connected(sky), now)).toEqual({ battery: 42, warn: false, title: "42%, 주행 가능 168km", note: "하늘 차, 오늘 08:12 기준" });
    expect(cardText("ev", connected({ ...sky, range_km: null }), now).title).toBe("42%");
    expect(cardText("fuel", connected(car({ range_km: null })))).toMatchObject({ title: "주행 가능 거리 없음", note: "초록 차" });
    expect(cardText("fuel", connected())).toMatchObject({ note: "블루링크에 등록한 차가 없습니다" });
  });
  it("돌아온 주소에서 내 차의 값만 읽는다", () => {
    expect(returned("#car_code=" + "a".repeat(43))).toEqual({ code: "a".repeat(43) });
    expect(returned("#car_code=짧음")).toHaveProperty("error");
    expect(returned("#car_error=denied")).toEqual({ error: "현대자동차 로그인을 마치지 않았습니다." });
    expect(returned("#map_code=" + "a".repeat(43))).toBeNull();
  });
});
