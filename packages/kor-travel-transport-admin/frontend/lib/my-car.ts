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
  warnings: z.array(z.string()).nullable(),
});
const stateSchema = z.object({
  state: z.enum(["none", "connected", "expired"]), notice: z.enum(["read_failed", "consent"]).nullable(), cars: z.array(carSchema),
});
export type MyCar = z.infer<typeof carSchema>;
export type MyCarState = z.infer<typeof stateSchema>;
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
export const km = (value: number) => `${value.toLocaleString("ko-KR")}km`;

const WARNING_NAMES: Record<string, string> = {
  low_fuel: "주유", tire_pressure: "타이어 공기압", lamp: "램프", smart_key_battery: "스마트키 배터리",
  washer_fluid: "워셔액", brake_oil: "브레이크 오일", engine_oil: "엔진 오일",
};
/** 답이 없으면 "없음"이 아니라 "확인 안 됨"이다. */
export const warningText = (warnings: MyCar["warnings"]) => !warnings ? "확인 안 됨"
  : warnings.length ? warnings.map(name => WARNING_NAMES[name] ?? "기타").join(", ") : "없음";
export function chargeText({ plug, charging }: MyCar) {
  if (charging) return plug === "fast" ? "급속 충전 중" : plug === "slow" ? "완속 충전 중" : "충전 중";
  return plug === "none" ? "충전기 연결 안 됨" : plug ? "충전기 연결됨" : "확인 안 됨";
}
export const lowFuel = (car: MyCar) => car.warnings?.includes("low_fuel") ?? false;

/** 지도 위 단추의 글. */
export function chipText(app: "fuel" | "ev", { state, cars }: MyCarState) {
  if (state === "none") return "내 차 연결";
  if (state === "expired") return "내 차 연결 끊김";
  const car = carFor(app, cars);
  if (app === "ev" && car && car.battery_percent !== null) return `내 차 ${car.battery_percent}%`;
  return car && car.range_km !== null ? `내 차 ${km(car.range_km)}` : "내 차";
}

/** PC 왼쪽 카드의 글. */
export function cardText(app: "fuel" | "ev", { state, cars }: MyCarState, now?: number) {
  const quiet = { battery: null, warn: false };
  if (state === "none") return { ...quiet, title: "내 차 연결", note: "블루링크에 등록한 차를 연결하세요" };
  if (state === "expired") return { ...quiet, title: "내 차 연결 끊김", note: "다시 연결하면 이어서 볼 수 있습니다" };
  const car = carFor(app, cars);
  if (!car) return { ...quiet, title: "내 차", note: "블루링크에 등록한 차가 없습니다" };
  const warn = app === "fuel" && lowFuel(car);
  const range = car.range_km === null ? null : `주행 가능 ${km(car.range_km)}`;
  if (app === "ev" && car.battery_percent !== null) {
    return { battery: car.battery_percent, warn, title: [`${car.battery_percent}%`, range].filter(Boolean).join(", "), note: `${car.name}, ${basis(car.battery_at, now)}` };
  }
  return { battery: null, warn, title: range ?? "주행 가능 거리 없음", note: range ? `${car.name}, ${basis(car.range_at, now)}` : car.name };
}

export class MyCarError extends Error {
  constructor(readonly status: number) { super(`my car ${status}`); }
}
/** 짧고 쉬운 말로 적은 실패 이유. */
export function failureOf(reason: unknown, fallback: string) {
  const status = reason instanceof MyCarError ? reason.status : 0;
  if (status === 429) return "방금 읽었습니다. 잠시 뒤 다시 읽어 주세요.";
  if (status === 409) return "연결 시간이 지났습니다. 다시 연결해 주세요.";
  return fallback;
}

export type MyCarChange = { primary: true } | { fuel: MyCarFuel | null };
type Method = "GET" | "POST" | "PATCH" | "DELETE";
type Send = (path: string, init: { method: Method; body?: string; signal?: AbortSignal }) => Promise<Pick<Response, "ok" | "status" | "json">>;

/** 웹은 자기 BFF로, 앱은 게이트웨이로 보낸다. */
export function myCarClient(send: Send) {
  async function call(path: string, method: Method, body?: unknown, signal?: AbortSignal) {
    const response = await send(path, { method, signal, body: method === "POST" || method === "PATCH" ? JSON.stringify(body ?? {}) : undefined });
    if (!response.ok) throw new MyCarError(response.status);
    return response.status === 204 ? null : await response.json() as unknown;
  }
  return {
    read: async (signal?: AbortSignal) => stateSchema.parse(await call("", "GET", undefined, signal)),
    refresh: async () => stateSchema.parse(await call("/refresh", "POST")),
    finish: async (code: string) => stateSchema.parse(await call("/finish", "POST", { code })),
    change: async (id: string, values: MyCarChange) => stateSchema.parse(await call(`/cars/${id}`, "PATCH", values)),
    disconnect: async () => { await call("", "DELETE"); },
    connect: async () => z.object({ authorize_url: z.url() }).parse(await call("/connect", "POST")).authorize_url,
  };
}
export const myCar = myCarClient((path, { body, ...init }) => fetch(`/api/my-car${path}`, {
  ...init, cache: "no-store", ...(body ? { headers: { "content-type": "application/json" }, body } : {}),
}));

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
