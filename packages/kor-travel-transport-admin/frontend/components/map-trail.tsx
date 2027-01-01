"use client";

import type { Map as MapLibreMap } from "maplibre-gl";
import { Undo2 } from "lucide-react";
import { useLayoutEffect, type RefObject } from "react";
import { useMap } from "vworld-map-web";
import { useBackDismiss } from "@kor-travel/ui/back-dismiss";
import { movedByHand } from "@/lib/side-detail";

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
  return <>{spots.map(({ id }) => <SpotLayer key={id} onBack={onBack} />)}</>;
}

export function MapTrailChip({ onBack, className }: { onBack: () => void; className: string }) {
  return <button type="button" className={className} onClick={onBack}><Undo2 aria-hidden="true" /><span>이전 위치로</span></button>;
}
