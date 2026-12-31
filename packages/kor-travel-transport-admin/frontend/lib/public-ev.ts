import { checkMapSession } from "./map-session-client";
import { z } from "zod";
import { statusIsFresh } from "./ev-stations";
import { errorRequestId, TransportError } from "./journey";

/** 충전 속도. 서버가 최대 출력으로 정한다(40kW 미만, 40kW 이상 100kW 미만, 100kW 이상). 출력을 모르면 null이다. */
const speed = z.enum(["slow", "fast", "rapid"]);
export type EvSpeed = z.infer<typeof speed>;
/** 낮은 속도부터 적는다. 번개 수는 이 차례(하나, 둘, 셋)다. */
export const EV_SPEEDS: readonly { speed: EvSpeed; name: string }[] = [
  { speed: "slow", name: "완속" },
  { speed: "fast", name: "급속" },
  { speed: "rapid", name: "초급속" },
];
const speedOf = (value: EvSpeed | null) => EV_SPEEDS.find(item => item.speed === value);
export const speedLabel = (value: EvSpeed | null) => value ? `${speedOf(value)?.name} 충전` : "충전 속도를 알 수 없음";

const id = z.string().regex(/^[A-Za-z0-9_-]{1,64}$/);
const text = z.string().nullable();
const count = z.number().int().nonnegative();
const power = z.number().nonnegative().nullable();
const time = z.iso.datetime({ offset: true });
const received = { status_received_at: time.nullable() };

const item = z.object({
  station_id: id, name: z.string(), address: text, longitude: z.number(), latitude: z.number(),
  speed: speed.nullable(), max_kw: power, available: count, total: count,
});
const map = z.object({
  ...received,
  counts: z.object({ stations: count, chargers: count, available: count }),
  clusters: z.array(z.object({ longitude: z.number(), latitude: z.number(), count: z.number().int().positive() })),
  items: z.array(item), nearest: z.array(item),
});
const search = z.object({ ...received, items: z.array(item), truncated: z.boolean() });
const charger = z.object({
  id: z.string().min(1), kw: power, status: text, updated: text,
  speed: speed.nullable(), kind_name: text, status_name: text,
});
const detail = z.object({
  ...received,
  item: z.object({
    station_id: id, name: z.string(), address: text, operator: text, hours: text,
    longitude: z.number().nullable(), latitude: z.number().nullable(),
    available: count, total: count, max_kw: power, chargers: z.array(charger).min(1),
  }),
});
export type EvItem = z.infer<typeof item>;
export type EvMap = z.infer<typeof map>;
export type EvSearch = z.infer<typeof search>;
export type EvDetail = z.infer<typeof detail>;
export type EvCharger = z.infer<typeof charger>;
export const readMap = (value: unknown): EvMap => map.parse(value);
export const readSearch = (value: unknown): EvSearch => search.parse(value);
export const readDetail = (value: unknown): EvDetail => detail.parse(value);

class NotPublished extends Error {}
/** 혼잡. 상태와 `Retry-After`를 담아 `loadWithTransientRetry`가 다시 물을 때를 정한다. */
class Busy extends TransportError {
  constructor(response: Response) { super("조회 혼잡", response.status, Number(response.headers.get("retry-after")) || 0, undefined, errorRequestId(response)); }
}
class Missing extends Error {}
export const isMissing = (error: unknown) => error instanceof Missing;
export function publicEvError(error: unknown) {
  if (error instanceof NotPublished) return "아직 공개된 충전소 자료가 없습니다.";
  if (error instanceof Busy) return "조회가 몰리고 있습니다. 잠시 후 다시 시도해 주세요.";
  return "충전소 정보를 불러오지 못했습니다.";
}

export async function loadPublicEv<T = unknown>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch("/api/public/ev/" + path, {
    credentials: "same-origin", redirect: "error", signal: AbortSignal.any([...signal ? [signal] : [], AbortSignal.timeout(30_000)]),
  });
  checkMapSession(response);
  if (response.status === 404) throw new Missing();
  if (response.status === 429) throw new Busy(response);
  if (response.status === 503) {
    const body = await response.json().catch(() => null) as { code?: unknown } | null;
    throw body?.code === "EXPORT_NO_HISTORY" ? new NotPublished() : new Busy(response);
  }
  if (!response.ok) throw new TransportError("조회 실패", response.status, 0, undefined, errorRequestId(response));
  return response.json();
}

/** 지도에서 시트에 가리지 않은 부분. */
export type EvView = { west: number; south: number; east: number; north: number; zoom: number; center: [number, number] };

/** 모두 고르면 속도를 빼서 출력을 모르는 충전소도 나오게 한다. 하나도 고르지 않으면 묻지 않는다. */
export function mapPath(view: EvView | null, speeds: readonly EvSpeed[]) {
  if (!view || !speeds.length) return null;
  const params = new URLSearchParams({
    min_lon: view.west.toFixed(5), min_lat: view.south.toFixed(5),
    max_lon: view.east.toFixed(5), max_lat: view.north.toFixed(5),
    zoom: String(Math.min(20, Math.max(4, Math.floor(view.zoom)))),
  });
  if (speeds.length < EV_SPEEDS.length) params.set("speed", speeds.join(","));
  return "map?" + params;
}
export const MIN_QUERY = 2;
export const detailPath = (stationId: string) => "stations/" + encodeURIComponent(stationId);
export const searchPath = (query: string) => [...query].length < MIN_QUERY ? null : "search?" + new URLSearchParams({ q: query });

/** 상태를 오래 받지 못하면 대기 수를 숨기고 전체 대수만 보인다. */
export const isStale = (receivedAt: string | null | undefined, now: number) => !statusIsFresh(receivedAt, now);

const seoul = (at: number) => new Date(at + 9 * 3_600_000);
/** 실행 환경의 언어 자료에 따라 "PM"으로 나오지 않도록 직접 적는다. */
function clock(at: number) {
  const time = seoul(at), hour = time.getUTCHours();
  return `${hour < 12 ? "오전" : "오후"} ${hour % 12 || 12}:${String(time.getUTCMinutes()).padStart(2, "0")}`;
}
const day = (at: number) => `${seoul(at).getUTCMonth() + 1}월 ${seoul(at).getUTCDate()}일`;
export function statusNote(receivedAt: string | null | undefined, now: number) {
  if (!receivedAt) return "대기 상태를 받지 못해 대기 수를 숨겼습니다";
  if (isStale(receivedAt, now)) return "대기 상태를 30분 넘게 받지 못해 대기 수를 숨겼습니다";
  const at = Date.parse(receivedAt);
  return `대기 상태 ${day(at)} ${clock(at)}에 받음`;
}
/** 원천의 `20261221141700`(한국 시각). 오늘이면 시각만 적는다. */
export function changedAt(value: string | null, now: number) {
  const match = /^(\d{4})(\d\d)(\d\d)(\d\d)(\d\d)(\d\d)$/.exec(value ?? "");
  const at = match ? Date.parse(`${match[1]}-${match[2]}-${match[3]}T${match[4]}:${match[5]}:${match[6]}+09:00`) : NaN;
  if (Number.isNaN(at)) return null;
  return day(at) === day(now) && now - at < 86_400_000 ? clock(at) : `${day(at)} ${clock(at)}`;
}

export const kilowatts = (value: number | null) => value === null ? "알 수 없음" : `${value} kW`;
export const waitingText = ({ available, total }: { available: number; total: number }, stale: boolean) =>
  stale ? `총 ${total}대` : `대기 ${available} / ${total}대`;
export function countsText({ stations, chargers, available }: EvMap["counts"], stale: boolean) {
  if (!stations) return "이 화면에는 없습니다. 지도를 옮기거나 넓혀 보세요.";
  const parts = [`충전소 ${stations.toLocaleString("ko-KR")}곳`, `충전기 ${chargers.toLocaleString("ko-KR")}대`];
  return [...parts, ...stale ? [] : [`대기 ${available.toLocaleString("ko-KR")}대`]].join(", ");
}
/** 높은 속도부터 "초급속 2대, 완속 1대". */
export function speedMix(chargers: readonly Pick<EvCharger, "speed">[]) {
  const parts = [...EV_SPEEDS].reverse().map(({ speed: value, name }) => [name, chargers.filter(item => item.speed === value).length] as const);
  return [...parts, ["알 수 없음", chargers.filter(item => item.speed === null).length] as const]
    .flatMap(([name, amount]) => amount ? [`${name} ${amount}대`] : []).join(", ");
}

function meters([longitude, latitude]: [number, number], to: { longitude: number; latitude: number }) {
  const rad = Math.PI / 180;
  const a = Math.sin((to.latitude - latitude) * rad / 2) ** 2
    + Math.cos(latitude * rad) * Math.cos(to.latitude * rad) * Math.sin((to.longitude - longitude) * rad / 2) ** 2;
  return 12_742_000 * Math.asin(Math.sqrt(a));
}
export const byDistance = (items: readonly EvItem[], from: [number, number]) =>
  items.map(value => ({ item: value, meters: meters(from, value) })).sort((a, b) => a.meters - b.meters);
type Plane = { getContainer(): { clientWidth: number; clientHeight: number }; getZoom(): number; project(at: [number, number]): { x: number; y: number } };
/** 아래 `bottom`, 왼쪽 `left`가 가려진 지도의 보이는 가운데로 `center`를 옮기면 지도가 실제로 움직이는지. */
export function wouldMove(map: Plane, center: [number, number], minZoom: number, bottom: number, left: number) {
  const { clientWidth, clientHeight } = map.getContainer();
  const zoom = map.getZoom(), shrink = 2 ** (Math.max(zoom, minZoom) - zoom);
  const { x, y } = map.project(center);
  return minZoom - zoom > .01 || Math.hypot(x - left / 2 / shrink - clientWidth / 2, y + bottom / 2 / shrink - clientHeight / 2) > 2;
}
export const distanceText = (value: number) => value < 100 ? "0.1km" : value < 10_000 ? `${(value / 1000).toFixed(1)}km` : `${Math.round(value / 1000)}km`;

/** 상세의 응답을 지도 표식의 모양으로 바꾼다. 좌표가 없으면 표식이 없다. */
export function itemOf({ item: station }: EvDetail): EvItem | null {
  const { station_id, name, address, longitude, latitude, max_kw, available, total, chargers } = station;
  if (longitude === null || latitude === null) return null;
  const top = [...EV_SPEEDS].reverse().find(({ speed: value }) => chargers.some(charger => charger.speed === value));
  return { station_id, name, address, longitude, latitude, max_kw, available, total, speed: top?.speed ?? null };
}

/** 공유 주소. 보던 자리나 거르기는 넣지 않는다. */
export const stationFromQuery = (query: string) => id.safeParse(new URLSearchParams(query).get("station")).data;
export const stationQuery = (stationId: string | undefined) => stationId ? "?" + new URLSearchParams({ station: stationId }) : "";
