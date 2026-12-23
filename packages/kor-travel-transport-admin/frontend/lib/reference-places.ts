import { seoulDate, hasCoordinates, type Place } from "./journey";

export function effectiveFerryServiceDate(serviceDate: string, today = seoulDate()) { return serviceDate < today ? today : serviceDate; }
export function referenceDescription(item: Pick<Place, "line_names" | "provider_id" | "latitude" | "longitude" | "daily_departures" | "location_needed">, rail: boolean) {
  return item.line_names.join(" · ") || [
    item.provider_id ? `${rail ? "역" : "항구"} 코드 ${item.provider_id}` : null,
    hasCoordinates(item) ? "지도 위치 제공" : rail ? "좌표 미등록" : "좌표 미등록 · 운항 검색 가능",
    item.location_needed ? `하루 시간표 최대 ${item.daily_departures ?? 0}건` : null,
  ].filter(Boolean).join(" · ");
}

/** 배가 있는데 좌표를 확인하지 못한 국내 항구. 시간표가 많은 곳부터 채우도록 그 순서로 준다. */
export function portsNeedingLocation<T extends Pick<Place, "daily_departures" | "location_needed">>(items: T[]): T[] {
  return items.filter((item) => item.location_needed).sort((a, b) => (b.daily_departures ?? 0) - (a.daily_departures ?? 0));
}
