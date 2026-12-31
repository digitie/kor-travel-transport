"use client";

import type { Map as MapLibreMap } from "maplibre-gl";
import { Undo2 } from "lucide-react";
import { useCallback, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { useMap } from "vworld-map-web";
import { useBackDismiss } from "@kor-travel/ui/back-dismiss";
import { movedByHand } from "@/lib/side-detail";

/** 앱이 지도를 옮기기 직전에 보던 자리. `with`는 그때 함께 바뀌는 화면 상태다(고른 지역 등). */
export type MapSpot<T> = { id: number; center: [number, number]; zoom: number; with: T };
const LIMIT = 20;

/**
 * 직전 위치 기록. 목록에서 주유소로 가기, 지역 이동, 내 위치, 묶음 확대처럼 앱이 지도를 옮길 때만 `leave`로 남긴다.
 * 손으로 옮긴 것은 남기지 않는다. `back`은 바로 앞 자리로 돌아가고, 자리마다 뒤로 가기 하나를 쓴다(`MapTrailLayers`).
 * `state`는 지도와 함께 되돌릴 화면 상태다. 위치 요청처럼 늦게 끝나는 일에서 불러도 그때의 것을 남긴다.
 */
export function useMapTrail<T>(state: T, restore: (state: T) => void) {
  const [spots, setSpots] = useState<MapSpot<T>[]>([]);
  const map = useRef<MapLibreMap | null>(null);
  const steering = useRef(false);
  const next = useRef(0);
  const latest = useRef({ state, moved: false });
  useLayoutEffect(() => { latest.current = { state, moved: spots.length > 0 }; });
  const leave = useCallback(() => {
    const of = map.current;
    const { state, moved } = latest.current;
    if (!of) return;
    // 앞의 이동이 끝나기 전에 또 옮기면 지나가던 자리가 아니라 처음 보던 자리로 돌아간다.
    if (moved && of.isMoving() && !steering.current) return;
    const { lng, lat } = of.getCenter();
    const spot = { id: ++next.current, center: [lng, lat] as [number, number], zoom: of.getZoom(), with: state };
    setSpots(previous => [...previous, spot].slice(-LIMIT));
  }, []);
  function back() {
    const spot = spots.at(-1);
    if (!spot) return;
    setSpots(previous => previous.filter(item => item !== spot));
    restore(spot.with);
    map.current?.easeTo({ center: spot.center, zoom: spot.zoom }, { byHand: true });
  }
  return { spots, leave, back, map, steering };
}

type Trail = { map: RefObject<MapLibreMap | null>; steering: RefObject<boolean> };

/** 지도 안에 두어 기록이 읽을 지도를 잇는다. */
export function MapTrailSource({ trail: { map: held, steering } }: { trail: Trail }) {
  const map = useMap();
  useLayoutEffect(() => {
    held.current = map;
    if (!map) return;
    const start = (event: object) => { steering.current = movedByHand(event) && !("byHand" in event); };
    map.on("movestart", start);
    return () => { map.off("movestart", start); held.current = null; };
  }, [map, held, steering]);
  return null;
}

function SpotLayer({ onBack }: { onBack: () => void }) {
  useBackDismiss({ open: true, onDismiss: onBack });
  return null;
}

/** 돌아갈 자리마다 뒤로 가기 하나. 그 뒤에 연 상세나 창이 먼저 닫힌다. */
export function MapTrailLayers({ spots, onBack }: { spots: { id: number }[]; onBack: () => void }) {
  return spots.map(({ id }) => <SpotLayer key={id} onBack={onBack} />);
}

export function MapTrailChip({ onBack, className }: { onBack: () => void; className: string }) {
  return <button type="button" className={className} onClick={onBack}><Undo2 aria-hidden="true" />이전 위치로</button>;
}
