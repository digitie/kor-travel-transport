import { z } from "zod";

import { FUEL_PRODUCT_LABELS } from "@/lib/transport-presentation";

/** 내 차(현대자동차 블루링크). 서버가 허용한 계정이 아니면 404이고, 그때는 화면에 아무것도 두지 않는다. */
const at = z.string().nullable();
const number = z.number().nullable();
const carSchema = z.object({
  id: z.string(), name: z.string(), kind: z.enum(["gasoline", "hybrid", "phev", "ev", "hydrogen", "unknown"]), primary: z.boolean(),
  fuel: z.enum(["B027", "B034", "D047", "K015"]).nullable(),
  range_km: number, range_at: at, odometer_km: number, odometer_at: at, battery_percent: number, battery_at: at,
  plug: z.enum(["none", "fast", "slow"]).nullable(), charging: z.boolean().nullable(), charge_at: at,
  warnings: z.array(z.string()).nullable(), warnings_unknown: z.boolean(),
  failed: z.array(z.string()),
});
const stateSchema = z.object({
  state: z.enum(["none", "connected", "expired"]), notice: z.enum(["read_failed", "consent"]).nullable(), listed: z.boolean(), reading: z.boolean(), cars: z.array(carSchema),
});
export type MyCar = z.infer<typeof carSchema>;
export type MyCarState = z.infer<typeof stateSchema>;
export const NO_CAR: MyCarState = { state: "none", notice: null, listed: false, reading: false, cars: [] };
export type MyCarFuel = NonNullable<MyCar["fuel"]>;

export const MY_CAR_FUELS = (["B027", "B034", "D047", "K015"] as const).map(code => ({ code, label: FUEL_PRODUCT_LABELS[code] }));
export const burnsFuel = (car: MyCar) => car.kind !== "ev" && car.kind !== "hydrogen";
export const chargeable = (car: MyCar) => car.kind === "ev" || car.kind === "phev";

/** 그 앱에서 볼 차. 대표 차가 맞으면 대표 차, 아니면 맞는 첫 차, 그것도 없으면 대표 차다. */
export function carFor(app: "fuel" | "ev", cars: readonly MyCar[]): MyCar | undefined {
  const primary = cars.find(car => car.primary) ?? cars[0];
  const fits = app === "fuel" ? burnsFuel : chargeable;
  return primary && fits(primary) ? primary : cars.find(fits) ?? primary;
}

const KST = 9 * 3_600_000;
const day = (time: number) => Math.floor((time + KST) / 86_400_000);
/** 차가 값을 보낸 때. "오늘 08:12", "어제 19:40", 그보다 앞이면 날짜를 쓴다. */
export function sentAt(value: string | null, now = Date.now()) {
  const time = value ? Date.parse(value) : NaN;
  if (Number.isNaN(time)) return null;
  const kst = new Date(time + KST), today = new Date(now + KST);
  const clock = `${String(kst.getUTCHours()).padStart(2, "0")}:${String(kst.getUTCMinutes()).padStart(2, "0")}`;
  const passed = day(now) - day(time);
  if (passed === 0) return `오늘 ${clock}`;
  if (passed === 1) return `어제 ${clock}`;
  const year = kst.getUTCFullYear() === today.getUTCFullYear() ? "" : `${kst.getUTCFullYear()}년 `;
  return `${year}${kst.getUTCMonth() + 1}월 ${kst.getUTCDate()}일 ${clock}`;
}
export const basis = (value: string | null, now?: number) => {
  const text = sentAt(value, now);
  return text ? `${text} 기준` : "기준 시각 확인 안 됨";
};
/** 거리와 다른 때에 보낸 값이면 그 값의 기준 시각. 같으면 거리 옆에 이미 있다. */
export function otherBasis(at: string | null, { range_at }: Pick<MyCar, "range_at">, now?: number) {
  const text = basis(at, now);
  return text === basis(range_at, now) ? null : text;
}
/** 배터리와 거리를 함께 보일 때의 기준 시각. 서로 다르면 각각 적는다. */
export function bothBasis(car: Pick<MyCar, "battery_percent" | "battery_at" | "range_km" | "range_at">, now?: number) {
  if (car.battery_percent === null) return basis(car.range_at, now);
  const battery = basis(car.battery_at, now);
  return car.range_km === null || !otherBasis(car.battery_at, car, now) ? battery : `배터리 ${battery}, 거리 ${basis(car.range_at, now)}`;
}
export const km = (value: number) => `${value.toLocaleString("ko-KR")}km`;

const WARNING_NAMES: Record<string, string> = {
  low_fuel: "주유", tire_pressure: "타이어 공기압", lamp: "램프", smart_key_battery: "스마트키 배터리",
  washer_fluid: "워셔액", brake_oil: "브레이크 오일", engine_oil: "엔진 오일",
};
/** 답이 없으면 "없음"이 아니라 "확인 안 됨"이다. */
export function warningText({ warnings, warnings_unknown }: Pick<MyCar, "warnings" | "warnings_unknown">) {
  if (!warnings) return "확인 안 됨";
  const names = warnings.map(name => WARNING_NAMES[name] ?? "기타");
  if (warnings_unknown) names.push("일부 확인 안 됨");
  return names.join(", ") || "없음";
}
/** 경고등 글의 색. */
export const warningTone = ({ warnings, warnings_unknown }: Pick<MyCar, "warnings" | "warnings_unknown">) =>
  warnings?.length ? "on" : !warnings || warnings_unknown ? "unknown" : undefined;
export function chargeText({ plug, charging }: MyCar) {
  if (charging) return plug === "fast" ? "급속 충전 중" : plug === "slow" ? "완속 충전 중" : "충전 중";
  return plug === "none" ? "충전기 연결 안 됨" : plug ? "충전기 연결됨" : "확인 안 됨";
}
export const chargeKnown = ({ plug, charging }: MyCar) => plug !== null || charging !== null;
/** 거리가 없을 때의 글. 읽지 못한 것과 차가 값을 보내지 않은 것은 다르다. */
export const rangeFailed = (car: MyCar) => car.range_km === null && car.failed.includes("range");
export const noRange = (car: MyCar) => rangeFailed(car) ? "주행 가능 거리를 읽지 못했습니다" : "주행 가능 거리 없음";
const batteryFailed = (car: MyCar) => car.battery_percent === null && car.failed.includes("battery");
export const batteryText = (car: MyCar) => car.battery_percent !== null ? `${car.battery_percent}%` : batteryFailed(car) ? "읽지 못함" : "확인 안 됨";
/** 이번에는 읽지 못해 앞서 읽은 값을 보이고 있다. */
const shownBefore = (car: MyCar) => car.failed.some(name =>
  name === "range" ? car.range_km !== null : name === "battery" ? car.battery_percent !== null : chargeKnown(car));

export const lowFuel = (car: MyCar) => car.warnings?.includes("low_fuel") ?? false;

/** 읽기가 길어져 서버가 뒤에서 마치는 중이다. 끝날 때까지 다시 확인한다. */
export const isReading = ({ state, reading }: MyCarState) => state === "connected" && reading;
/** 차 목록을 실제로 받았는데 비어 있다. */
export const hasNoCars = ({ listed, cars }: MyCarState) => listed && !cars.length;
/** 현대자동차 개발자 콘솔에 등록하지 않아 값이 거절됐다. 기다려도 읽히지 않는다. */
const isUnregistered = (car: MyCar) => car.failed.includes("unregistered");
/** 마지막 읽기를 알리는 글. */
export function noticeText(data: MyCarState) {
  const { state, notice, listed, cars } = data;
  if (state !== "connected") return "";
  if (isReading(data)) return listed ? "새 값을 읽는 중입니다. 끝나면 바로 보여 드립니다." : "차 정보를 읽는 중입니다.";
  if (notice === "consent") return "현대자동차에서 차 정보 제공에 동의해야 값을 볼 수 있습니다.";
  if (!listed) return "아직 차 정보를 읽지 못했습니다. 잠시 뒤 다시 읽어 주세요.";
  if (!notice) return "";
  const unregistered = cars.filter(isUnregistered);
  const failed = cars.filter(car => car.failed.length && !isUnregistered(car));
  // 일부 차만 읽지 못했으면 어느 차인지 적는다.
  const names = unregistered.length < cars.length ? unregistered.map(car => car.name).join(", ") + ": " : "";
  const notRegistered = unregistered.length ? `${names}현대자동차 개발자 콘솔에 등록하지 않은 차입니다. 콘솔에 등록한 뒤 다시 읽어 주세요.` : "";
  if (notRegistered && !failed.length) return notRegistered;
  const whose = failed.length < cars.length ? failed.map(car => car.name + "의 ").join("") : "";
  return (notRegistered && notRegistered + " ") + (failed.some(shownBefore) ? `${whose}새 값을 읽지 못해 마지막 값을 보여 드립니다.` : `${whose}일부 값을 읽지 못했습니다. 잠시 뒤 다시 읽어 주세요.`);
}

/** 지도 위 단추의 글. */
export function chipText(app: "fuel" | "ev", { state, cars }: MyCarState) {
  if (state === "none") return "내 차 연결";
  if (state === "expired") return "내 차 연결 끊김";
  const car = carFor(app, cars);
  if (app === "ev" && car && car.battery_percent !== null) return `내 차 ${car.battery_percent}%`;
  return car && car.range_km !== null ? `내 차 ${km(car.range_km)}` : "내 차";
}

/** PC 왼쪽 카드의 글. */
export function cardText(app: "fuel" | "ev", data: MyCarState, now?: number) {
  const { state, notice, cars } = data;
  const quiet = { battery: null, warn: false };
  if (state === "none") return { ...quiet, title: "내 차 연결", note: "블루링크에 등록한 차를 연결하세요" };
  if (state === "expired") return { ...quiet, title: "내 차 연결 끊김", note: "다시 연결하면 이어서 볼 수 있습니다" };
  const car = carFor(app, cars);
  if (!car) {
    return { ...quiet, title: "내 차", note: hasNoCars(data) ? "블루링크에 등록한 차가 없습니다" : notice === "consent" ? "차 정보 제공에 동의해야 합니다"
      : isReading(data) ? "차 정보를 읽는 중입니다" : "아직 차 정보를 읽지 못했습니다" };
  }
  const warn = app === "fuel" && lowFuel(car);
  const range = car.range_km === null ? null : `주행 가능 ${km(car.range_km)}`;
  if (app === "ev" && car.battery_percent !== null) {
    return { battery: car.battery_percent, warn, title: [`${car.battery_percent}%`, range].filter(Boolean).join(", "), note: `${car.name}, ${bothBasis(car, now)}` };
  }
  if (app === "ev" && batteryFailed(car)) {
    return { battery: null, warn, title: "배터리를 읽지 못했습니다", note: range ? `${car.name}, ${range}, ${basis(car.range_at, now)}` : car.name };
  }
  return { battery: null, warn, title: range ?? noRange(car), note: range ? `${car.name}, ${basis(car.range_at, now)}` : car.name };
}

export class MyCarError extends Error {
  constructor(readonly status: number) { super(`my car ${status}`); }
}
/** 쓸 수 없는 계정이다(로그아웃, 다른 계정, 허용에서 빠짐). 보이던 차를 바로 지운다. */
export const gone = (reason: unknown) => reason instanceof MyCarError && reason.status === 404;
/** 짧고 쉬운 말로 적은 실패 이유. */
export function failureOf(reason: unknown, fallback: string) {
  const status = reason instanceof MyCarError ? reason.status : 0;
  if (status === 429) return "방금 읽었습니다. 잠시 뒤 다시 읽어 주세요.";
  if (status === 409) return "연결 시간이 지났습니다. 다시 연결해 주세요.";
  return fallback;
}

export const NOT_REVOKED = "연결을 끊고 차 정보를 지웠습니다. 현대자동차 쪽 해지는 확인하지 못했습니다. 현대자동차 계정에서도 연결된 서비스를 확인해 주세요.";

const OLD_NOT_REVOKED = "다시 연결했습니다. 앞 연결은 현대자동차 쪽 해지를 확인하지 못했습니다. 연결을 끊을 때 현대자동차 계정에서도 연결된 서비스를 확인해 주세요.";

export type MyCarChange = { primary: true } | { fuel: MyCarFuel | null };
type Method = "GET" | "POST" | "PATCH" | "DELETE";
type Send = (path: string, init: { method: Method; body?: string; signal?: AbortSignal }) => Promise<Pick<Response, "ok" | "status" | "json">>;

/** 웹은 자기 BFF로, 앱은 게이트웨이로 보낸다. */
export function myCarClient(send: Send) {
  async function call(path: string, method: Method, body?: unknown, signal?: AbortSignal) {
    const response = await send(path, { method, signal, body: method === "POST" || method === "PATCH" ? JSON.stringify(body ?? {}) : undefined });
    if (!response.ok) throw new MyCarError(response.status);
    return await response.json() as unknown;
  }
  return {
    read: async (signal?: AbortSignal) => stateSchema.parse(await call("", "GET", undefined, signal)),
    refresh: async () => stateSchema.parse(await call("/refresh", "POST")),
    /** 연결한 값과 함께 알릴 글. 앞 연결의 해지를 확인하지 못했을 때만 있다. */
    finish: async (code: string) => {
      const { previous_revoked, ...data } = stateSchema.extend({ previous_revoked: z.boolean() }).parse(await call("/finish", "POST", { code }));
      return { data, message: previous_revoked ? "" : OLD_NOT_REVOKED };
    },
    change: async (id: string, values: MyCarChange) => stateSchema.parse(await call(`/cars/${id}`, "PATCH", values)),
    /** 우리 쪽은 모두 지웠다. 현대자동차 쪽 해지까지 확인했는지 답한다. */
    disconnect: async () => z.object({ revoked: z.boolean() }).parse(await call("", "DELETE")).revoked,
    connect: async () => z.object({ authorize_url: z.url() }).parse(await call("/connect", "POST")).authorize_url,
  };
}
export const myCar = myCarClient((path, { body, ...init }) => fetch(`/api/my-car${path}`, {
  ...init, cache: "no-store", ...(body ? { headers: { "content-type": "application/json" }, body } : {}),
}));

/** "다시 읽기". 방금 읽었다는 답(429)이면 그사이 저장한 값으로 맞춘 뒤 까닭을 알린다. */
export async function reread(client: Pick<typeof myCar, "refresh" | "read">, show: (next: MyCarState) => Promise<unknown>) {
  try { await show(await client.refresh()); } catch (reason) {
    if (!(reason instanceof MyCarError) || reason.status !== 429) throw reason;
    await show(await client.read().catch((failed: unknown) => { throw gone(failed) ? failed : reason; }));
    throw reason;
  }
}

/** 현대자동차에서 돌아온 주소의 결과. 한 번 읽고 주소에서 지운다. */
export function returned(hash: string): { code: string } | { error: string } | null {
  const params = new URLSearchParams(hash.slice(1));
  const code = params.get("car_code");
  if (code && /^[\w-]{43}$/.test(code)) return { code };
  if (code || params.has("car_error")) {
    return { error: params.get("car_error") === "denied" ? "현대자동차 로그인을 마치지 않았습니다." : "연결 시간이 지났습니다. 다시 연결해 주세요." };
  }
  return null;
}
