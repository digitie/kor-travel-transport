import { describe, expect, it, vi } from "vitest";
import { basis, bothBasis, cardText, carFor, chargeText, chipText, lowFuel, myCarClient, MyCarError, NO_CAR, noticeText, otherBasis, reread, returned, sentAt, warningText, type MyCar, type MyCarState } from "./my-car";

const car = (value: Partial<MyCar> = {}): MyCar => ({
  id: "1", name: "초록 차", kind: "gasoline", primary: true, fuel: null, range_km: 312, range_at: null, odometer_km: null, odometer_at: null,
  battery_percent: null, battery_at: null, plug: null, charging: null, charge_at: null, warnings: null, warnings_unknown: false, failed: [], ...value,
});
const connected = (...cars: MyCar[]): MyCarState => ({ state: "connected", notice: null, listed: true, reading: false, cars });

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
    const warnings = (names: string[] | null, unknown = false) => warningText({ warnings: names, warnings_unknown: unknown });
    expect(warnings(null, true)).toBe("확인 안 됨");
    expect(warnings([])).toBe("없음");
    expect(warnings(["low_fuel", "tire_pressure"])).toBe("주유, 타이어 공기압");
    expect(warnings(["washer_fluid"], true)).toBe("워셔액, 일부 확인 안 됨");
    expect(warnings([], true)).toBe("일부 확인 안 됨");
    expect(chargeText(car())).toBe("확인 안 됨");
    expect(chargeText(car({ plug: "none", charging: false }))).toBe("충전기 연결 안 됨");
    expect(chargeText(car({ plug: "fast", charging: true }))).toBe("급속 충전 중");
    expect(lowFuel(car())).toBe(false);
  });
  it("지도 위 단추의 글", () => {
    expect(chipText("fuel", connected(car()))).toBe("내 차 312km");
    expect(chipText("ev", connected(car({ kind: "ev", battery_percent: 42 })))).toBe("내 차 42%");
    expect(chipText("fuel", connected(car({ range_km: null })))).toBe("내 차");
    expect(chipText("fuel", NO_CAR)).toBe("내 차 연결");
    expect(chipText("ev", { ...connected(car()), state: "expired" })).toBe("내 차 연결 끊김");
  });
  it("PC 카드의 글", () => {
    const now = Date.parse("2027-01-02T01:00:00Z"), at = "2027-01-01T23:12:00Z";
    const sky = car({ name: "하늘 차", kind: "ev", range_km: 168, range_at: at, battery_percent: 42, battery_at: at });
    expect(cardText("fuel", connected(car({ range_at: at, warnings: ["low_fuel"] })), now)).toEqual({ battery: null, warn: true, title: "주행 가능 312km", note: "초록 차, 오늘 08:12 기준" });
    expect(cardText("ev", connected(sky), now)).toEqual({ battery: 42, warn: false, title: "42%, 주행 가능 168km", note: "하늘 차, 오늘 08:12 기준" });
    expect(cardText("ev", connected({ ...sky, range_km: null }), now).title).toBe("42%");
    expect(cardText("fuel", connected(car({ range_km: null })))).toMatchObject({ title: "주행 가능 거리 없음", note: "초록 차" });
    expect(cardText("fuel", connected())).toMatchObject({ note: "블루링크에 등록한 차가 없습니다" });
    expect(cardText("fuel", connected(car({ range_km: null, failed: ["range"] })))).toMatchObject({ title: "주행 가능 거리를 읽지 못했습니다", note: "초록 차" });
    expect(cardText("ev", connected({ ...sky, battery_percent: null, failed: ["battery"] }), now)).toEqual({ battery: null, warn: false, title: "배터리를 읽지 못했습니다", note: "하늘 차, 주행 가능 168km, 오늘 08:12 기준" });
    const unread = { ...connected(), listed: false, reading: true };
    expect(cardText("fuel", { ...unread, reading: false, notice: "consent" })).toMatchObject({ title: "내 차", note: "차 정보 제공에 동의해야 합니다" });
    expect(cardText("fuel", unread)).toMatchObject({ title: "내 차", note: "차 정보를 읽는 중입니다" });
    expect(cardText("ev", { ...unread, reading: false, notice: "read_failed" })).toMatchObject({ title: "내 차", note: "아직 차 정보를 읽지 못했습니다" });
  });
  it("값마다 보낸 때가 다르면 각각 적는다", () => {
    const now = Date.parse("2027-01-02T01:00:00Z"), at = "2027-01-01T23:12:00Z", before = "2027-01-01T10:40:00Z";
    const sky = car({ name: "하늘 차", kind: "ev", range_km: 168, range_at: before, battery_percent: 42, battery_at: at });
    expect(bothBasis(sky, now)).toBe("배터리 오늘 08:12 기준, 거리 어제 19:40 기준");
    expect(cardText("ev", connected(sky), now).note).toBe("하늘 차, 배터리 오늘 08:12 기준, 거리 어제 19:40 기준");
    expect(bothBasis({ ...sky, range_km: null, range_at: null }, now)).toBe("오늘 08:12 기준");
    expect(bothBasis({ ...sky, battery_percent: null, battery_at: null }, now)).toBe("어제 19:40 기준");
    expect(otherBasis(at, sky, now)).toBe("오늘 08:12 기준");
    // 초만 다르면 같은 때로 본다.
    expect(otherBasis("2027-01-01T10:40:30Z", sky, now)).toBeNull();
  });
  it("차 목록을 받기 전에는 까닭만 알린다", () => {
    const unread = { ...connected(), listed: false };
    expect(noticeText({ ...unread, reading: true })).toBe("차 정보를 읽는 중입니다.");
    expect(noticeText({ ...unread, notice: "read_failed" })).toBe("아직 차 정보를 읽지 못했습니다. 잠시 뒤 다시 읽어 주세요.");
    expect(noticeText(connected())).toBe("");
    expect(noticeText({ ...unread, state: "expired", notice: "read_failed" })).toBe("");
  });
  it("읽지 못한 차와 값을 알리고, 보여 줄 값이 없으면 마지막 값이라고 하지 않는다", () => {
    const failed = (...cars: MyCar[]) => noticeText({ ...connected(...cars), notice: "read_failed" });
    const sky = car({ name: "하늘 차", kind: "ev", range_km: 168, battery_percent: 42 });
    expect(failed(car({ failed: ["range"] }))).toBe("새 값을 읽지 못해 마지막 값을 보여 드립니다.");
    expect(failed(car({ range_km: null, odometer_km: 24180, failed: ["range"] }))).toBe("일부 값을 읽지 못했습니다. 잠시 뒤 다시 읽어 주세요.");
    expect(failed(car(), { ...sky, failed: ["battery"] })).toBe("하늘 차의 새 값을 읽지 못해 마지막 값을 보여 드립니다.");
    expect(failed(car(), { ...sky, battery_percent: null, failed: ["battery"] })).toBe("하늘 차의 일부 값을 읽지 못했습니다. 잠시 뒤 다시 읽어 주세요.");
    expect(failed(car(), { ...sky, failed: ["charge"] })).toBe("하늘 차의 일부 값을 읽지 못했습니다. 잠시 뒤 다시 읽어 주세요.");
    expect(failed()).toBe("일부 값을 읽지 못했습니다. 잠시 뒤 다시 읽어 주세요.");
    // 콘솔에 등록하지 않은 차는 기다려도 읽히지 않는다.
    const unregistered = car({ failed: ["range", "unregistered"] }), message = "현대자동차 개발자 콘솔에 등록하지 않은 차입니다. 콘솔에 등록한 뒤 다시 읽어 주세요.";
    expect(failed(unregistered)).toBe(message);
    expect(failed(car({ failed: ["unregistered"] }))).toBe(message);
    expect(failed(unregistered, sky)).toBe(`초록 차: ${message}`);
    expect(failed(unregistered, { ...sky, failed: ["range", "unregistered"] })).toBe(message);
    expect(failed(unregistered, { ...sky, battery_percent: null, failed: ["battery"] })).toBe(`초록 차: ${message} 하늘 차의 일부 값을 읽지 못했습니다. 잠시 뒤 다시 읽어 주세요.`);
    expect(noticeText({ ...connected(car()), reading: true, notice: "read_failed" })).toBe("새 값을 읽는 중입니다. 끝나면 바로 보여 드립니다.");
  });
  it("연결을 마치면 앞 연결의 해지를 확인하지 못했을 때만 알린다", async () => {
    const answer = (previous_revoked: boolean) => myCarClient(async () => Response.json({ ...connected(car()), previous_revoked })).finish("x");
    expect(await answer(true)).toEqual({ data: connected(car()), message: "" });
    expect((await answer(false)).message).toContain("앞 연결은 현대자동차 쪽 해지를 확인하지 못했습니다.");
  });
  it("방금 읽었다는 답이면 저장한 값으로 맞춘 뒤 까닭을 알린다", async () => {
    const fail = (status: number) => () => Promise.reject(new MyCarError(status)), stored = connected(car());
    const show = vi.fn();
    await expect(reread({ refresh: fail(429), read: async () => stored }, show)).rejects.toMatchObject({ status: 429 });
    expect(show.mock.calls).toEqual([[stored]]);
    show.mockClear();
    await expect(reread({ refresh: fail(429), read: fail(404) }, show)).rejects.toMatchObject({ status: 404 });
    await expect(reread({ refresh: fail(429), read: fail(503) }, show)).rejects.toMatchObject({ status: 429 });
    const read = vi.fn();
    await expect(reread({ refresh: fail(502), read }, show)).rejects.toMatchObject({ status: 502 });
    expect(read).not.toHaveBeenCalled();
    expect(show).not.toHaveBeenCalled();
  });
  it("돌아온 주소에서 내 차의 값만 읽는다", () => {
    expect(returned("#car_code=" + "a".repeat(43))).toEqual({ code: "a".repeat(43) });
    expect(returned("#car_code=짧음")).toHaveProperty("error");
    expect(returned("#car_error=denied")).toEqual({ error: "현대자동차 로그인을 마치지 않았습니다." });
    expect(returned("#map_code=" + "a".repeat(43))).toBeNull();
  });
});
