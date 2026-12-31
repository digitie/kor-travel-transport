import { Popover, PopoverTrigger, PopoverContent } from "@kor-travel/ui/popover";
import { Info, CircleHelpIcon } from "lucide-react";
import { MapRow } from "@kor-travel/ui/map-shell";
import { distanceText, EV_SPEEDS, kilowatts, waitingText, type EvItem, type EvSpeed } from "@/lib/public-ev";

const BOLT = "M4 14a1 1 0 0 1-.78-1.63l9.9-10.2a.5.5 0 0 1 .86.46l-1.92 6.02A1 1 0 0 0 13 10h7a1 1 0 0 1 .78 1.63l-9.9 10.2a.5.5 0 0 1-.86-.46l1.92-6.02A1 1 0 0 0 11 14z";

/** 충전 속도의 번개 수. 색을 구별하지 못해도 하나, 둘, 셋으로 알아본다. */
export function Bolts({ speed }: { speed: EvSpeed | null }) {
  if (!speed) return <CircleHelpIcon aria-hidden="true" />;
  return EV_SPEEDS.slice(0, EV_SPEEDS.findIndex(item => item.speed === speed) + 1).map(item =>
    <svg key={item.speed} viewBox="4 2 16 20" fill="currentColor" aria-hidden="true"><path d={BOLT} /></svg>);
}

/** 칩과 목록에 쓰는 작은 표시. 지도 표식과 같은 색과 번개 수다. */
export function SpeedMark({ speed, station, chosen }: { speed: EvSpeed | null; station?: string; chosen?: boolean }) {
  return <i className="ev-speed" data-speed={speed ?? "unknown"} data-station={station} data-chosen={chosen || undefined} aria-hidden="true"><Bolts speed={speed} /></i>;
}

export function StationRow({ item, meters, stale, chosen = false, onSelect }: { item: EvItem; meters?: number; stale: boolean; chosen?: boolean; onSelect: (item: EvItem) => void }) {
  return <MapRow mark={<SpeedMark speed={item.speed} station={item.station_id} chosen={chosen} />} title={<>{item.name || item.station_id}{chosen && <span className="sr-only"> (고른 곳)</span>}</>} aside={meters === undefined ? null : distanceText(meters)}
    lines={[<><b>{waitingText(item, stale)}</b>, 최대 {kilowatts(item.max_kw)}</>, item.address]} onSelect={() => onSelect(item)} />;
}

export function UpdateInfo({ note }: { note: string }) {
  return <Popover backDismiss>
    <PopoverTrigger asChild><button type="button" className="ev-info" aria-label="대기 상태 업데이트 시각"><Info aria-hidden /></button></PopoverTrigger>
    <PopoverContent aria-label="대기 상태 업데이트 시각" side="top" collisionPadding={12} className="w-auto max-w-[90vw] text-sm">{note}</PopoverContent>
  </Popover>;
}
