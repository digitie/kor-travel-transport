"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { Map as MapLibreMap } from "maplibre-gl";

type View = { center: [number, number]; zoom: number };
/** 상세를 열기 직전의 자리. `after`보다 나중에 남긴 자리는 상세를 연 채 옮긴 것이다. */
type Home = View & { after: number };
/** 앱이 지도를 옮기기 직전에 보던 자리. `with`는 지도와 함께 되돌릴 화면 상태다(고른 지역 등). */
export type MapSpot<T> = View & { id: number; with: T; undo?: () => void; detail: boolean; home?: Home };
/** `undo`는 옮기면서 바뀐 것을 되돌린다. `detail`은 옮기면서 상세를 닫는다는 뜻이고, 돌아오면 그 상세가 다시 열린다. `to`는 갈 곳이다. 이미 그곳에 있으면 자리를 남기지 않는다. */
type Leaving = { undo?: () => void; detail?: boolean; to?: [number, number] };
const LIMIT = 20;

function viewOf(map: MapLibreMap): View {
  const { lng, lat } = map.getCenter();
  return { center: [lng, lat], zoom: map.getZoom() };
}
const same = (a: View, b: View) => Math.abs(a.zoom - b.zoom) < .001 && a.center.every((value, axis) => Math.abs(value - b.center[axis]) < 1e-6);

/**
 * 직전 위치 기록. 뒤로 가기와 "이전 위치로"는 바로 앞 자리로 돌아가고(`back`), 자리마다 뒤로 가기 하나를 쓴다(`MapTrailLayers`).
 *
 * - `leave`: 목록에서 주유소로 가기, 지역 이동, 내 위치, 묶음 확대처럼 앱이 지도를 옮기기 직전에 부른다. 손으로 옮긴 것은 남기지 않는다.
 * - `remember`: 상세를 열거나 다른 상세로 바꾸기 직전에 부른다. 여러 번 바꿔도 돌아갈 곳은 처음 자리 하나이고, 앞 상세에서 옮긴 자리는 버린다.
 * - `settle`: 상세가 열리거나 닫혀 지도의 여백이 정해진 뒤에 부른다. 상세를 닫았으면 그 상세를 열기 전 자리로 돌아간다.
 *
 * `state`는 지도와 함께 되돌릴 화면 상태다. 위치 요청처럼 늦게 끝나는 일에서 불러도 그때의 것을 남긴다.
 */
export function useMapTrail<T>(state: T, restore: (state: T) => void) {
  const [spots, setSpots] = useState<MapSpot<T>[]>([]);
  /** 상세를 연 때까지 남긴 자리의 마지막 번호. 이 뒤의 자리만 상세를 연 채 돌아갈 수 있다. */
  const [floor, setFloor] = useState(0);
  const map = useRef<MapLibreMap | null>(null);
  /** 손으로 옮기는 중이다. */
  const steering = useRef(false);
  const next = useRef(0);
  const home = useRef<Home>(undefined);
  /** 상세가 열려 있다. */
  const opened = useRef(false);
  /** 상세를 다시 연 뒤에 돌아갈 자리. */
  const arriving = useRef<View>(undefined);
  /** 돌아가는 중인 자리. 그 사이에 다시 옮기면 지나가던 자리가 아니라 이 자리를 남긴다. */
  const returning = useRef<View>(undefined);
  /** 마지막으로 옮겨 간 곳과 그때의 지도. */
  const landed = useRef<{ to: [number, number]; view: View }>(undefined);
  const latest = useRef({ state, spots, restore });
  useLayoutEffect(() => { latest.current = { state, spots, restore }; });

  const here = useCallback((of: MapLibreMap) => !steering.current && of.isMoving() && returning.current || viewOf(of), []);
  const go = useCallback((view: View, how: object) => {
    const of = map.current;
    if (!of || same(viewOf(of), view)) return;
    of.easeTo({ center: view.center, zoom: view.zoom }, how);
    returning.current = view;
    void of.once("moveend", () => { if (returning.current === view) returning.current = undefined; });
  }, []);

  const leave = useCallback(({ undo, detail = false, to }: Leaving = {}) => {
    const of = map.current;
    if (!of) return;
    const last = landed.current;
    // 같은 곳으로 다시 옮기면 지도가 그대로다. 남기면 뒤로 가기가 한 번 헛돈다.
    if (!detail && to && last && !of.isMoving() && same(viewOf(of), last.view) && of.project(to).dist(of.project(last.to)) <= 2) return;
    landed.current = undefined;
    if (to) void of.once("moveend", () => { landed.current = { to, view: viewOf(of) }; });
    const { state, spots } = latest.current;
    // 앞의 이동이 끝나기 전에 또 옮기면 지나가던 자리가 아니라 처음 보던 자리로 돌아간다.
    if (!detail && spots.length && of.isMoving() && !steering.current && !returning.current) return;
    // 주소로 연 상세는 열기 전 자리가 없다. 처음 옮기기 직전을 대신 삼아 닫을 때 함께 돌아가게 한다.
    if (!detail && opened.current && !home.current) home.current = { ...here(of), after: next.current };
    const spot = { ...here(of), id: ++next.current, with: state, undo, detail, home: detail ? home.current : undefined };
    if (detail) home.current = undefined;
    setSpots(previous => [...previous, spot].slice(-LIMIT));
  }, [here]);

  const remember = useCallback(() => {
    const from = home.current;
    if (from) setSpots(previous => previous.some(spot => spot.id > from.after) ? previous.filter(spot => spot.id <= from.after) : previous);
    else if (map.current) home.current = { ...here(map.current), after: next.current };
  }, [here]);

  const settle = useCallback((detail: boolean) => {
    const target = arriving.current, from = home.current;
    arriving.current = undefined;
    opened.current = detail;
    setFloor(detail ? from?.after ?? next.current : 0);
    // 다시 연 상세의 높이가 늦게 정해져도 되돌린 가운데를 지킨다(`SideInset`).
    if (target) { go(target, { byHand: true, reopened: true }); return; }
    if (detail || !from) return;
    home.current = undefined;
    const { spots, restore } = latest.current;
    // 닫은 상세에서 옮긴 자리는 버린다. 남기면 "이전 위치로"가 이미 없는 상세의 자리로 간다.
    const dropped = spots.find(spot => spot.id > from.after);
    if (dropped) {
      setSpots(previous => previous.filter(spot => spot.id <= from.after));
      restore(dropped.with);
    }
    // 이용자가 볼 곳을 바꾼 이동이 아니므로 붙들어 둔 목록과 초점을 지킨다.
    go(from, {});
  }, [go]);

  const back = useCallback(() => {
    const { spots, restore } = latest.current;
    const spot = spots.at(-1);
    if (!spot) return;
    setSpots(previous => previous.filter(item => item !== spot));
    restore(spot.with);
    spot.undo?.();
    // 상세를 다시 열면 지도의 여백이 바뀐다. 여백을 맞춘 뒤(`settle`) 옮긴다.
    if (spot.detail) {
      home.current = spot.home;
      arriving.current = spot;
      // 유종을 바꿔 그 주유소가 빠졌으면 상세가 열리지 않는다. 지도만 돌아간다.
      setTimeout(() => {
        if (arriving.current !== spot) return;
        arriving.current = home.current = undefined;
        go(spot, { byHand: true });
      }, 500);
    }
    else {
      // 아직 열리지 않은 상세의 자리로 다시 끌려가지 않게 한다.
      if (arriving.current) arriving.current = home.current = undefined;
      go(spot, { byHand: true });
    }
  }, [go]);

  // 지도를 내리면 끝나지 않은 이동을 잊는다.
  useEffect(() => () => { returning.current = arriving.current = landed.current = undefined; }, []);
  // 상세가 열려 있으면 뒤로 가기는 상세부터 닫는다. 그보다 앞의 자리로는 단추로도 건너뛰지 않는다.
  const canReturn = (spots.at(-1)?.id ?? 0) > floor;
  return { spots, canReturn, leave, remember, settle, back, map, steering };
}

export type MapTrail = Pick<ReturnType<typeof useMapTrail>, "leave" | "remember" | "settle">;
