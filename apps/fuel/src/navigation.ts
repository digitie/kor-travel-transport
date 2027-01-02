import type { PublicFuelStatisticsView } from "@web/lib/public-fuel-statistics";
import type { Region } from "./Filters";
import type { Camera, StationRef } from "./model";

/** 지도 위에 여는 창. 연 순서대로 쌓고 뒤로 가기는 맨 위의 하나만 닫는다. */
export type Layer =
  | { page: "filters" | "region" | "order" | "style" | "area" | "car" }
  | { page: "car-fuel"; car: string }
  | { page: "stats"; view?: PublicFuelStatisticsView }
  | { page: "station"; station: StationRef }
  | { page: "overlap"; near: StationRef[] };
/** 앱이 지도를 옮기기 직전에 보던 자리와 고른 지역, 열려 있던 창. */
export type Spot = {
  center: Camera["center"];
  zoom: number;
  region: Region | null;
  layers: Layer[];
};
export type Target = Pick<Camera, "center" | "zoom">;
export type Nav = { layers: Layer[]; trail: Spot[] };

const limit = 20;
const same = (a: Layer | undefined, b: Layer) => {
  if (a?.page !== b.page) return false;
  return a.page !== "station" || b.page !== "station"
    ? true
    : a.station.id === b.station.id;
};

/** 두 번 눌러도 같은 창을 겹쳐 열지 않는다. */
export function openLayer(nav: Nav, layer: Layer): Nav {
  if (same(nav.layers.at(-1), layer)) return nav;
  return { ...nav, layers: [...nav.layers, layer] };
}

/** 창이 스스로 닫힐 때. 이미 닫힌 창이 늦게 다시 닫아도 다른 창을 닫지 않는다. */
export function closeLayer(nav: Nav, layer: Layer): Nav {
  const at = nav.layers.indexOf(layer);
  return at < 0 ? nav : { ...nav, layers: nav.layers.slice(0, at) };
}

/** 두 자리가 화면에서 2px 안에 있다. */
export const near = (a: Target, b: Target) => {
  const limit = 720 / (512 * 2 ** b.zoom);
  return (
    Math.abs(a.zoom - b.zoom) < 0.01 &&
    Math.abs(a.center[0] - b.center[0]) < limit &&
    Math.abs(a.center[1] - b.center[1]) < limit
  );
};

/** 앱이 지도를 옮긴다. 창을 모두 닫고, 지금 자리를 돌아올 곳으로 남긴다. 이미 `to`에 있으면 남기지 않는다. 고른 지역이 바뀌면 `to`를 주지 않는다. */
export function leaveSpot(
  nav: Nav,
  { center, zoom }: Camera,
  region: Region | null = null,
  to?: Target,
): Nav {
  const last = nav.trail.at(-1);
  const still =
    !nav.layers.length &&
    last?.zoom === zoom &&
    last.region === region &&
    last.center[0] === center[0] &&
    last.center[1] === center[1];
  const there = !nav.layers.length && to && near({ center, zoom }, to);
  if (still || there) return nav;
  const spot = { center, zoom, region, layers: nav.layers };
  return { layers: [], trail: [...nav.trail, spot].slice(-limit) };
}

/** 바로 앞 자리로 돌아간 상태. 돌아갈 자리가 없으면 undefined다. */
export function returnToSpot(nav: Nav): { nav: Nav; spot: Spot } | undefined {
  const spot = nav.trail.at(-1);
  if (!spot) return;
  return { spot, nav: { layers: spot.layers, trail: nav.trail.slice(0, -1) } };
}
