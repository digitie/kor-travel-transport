/** 공개 화면이 가격을 "오래됨"으로 알리는 기준. 마지막 성공 뒤 24시간이 넘어야 한다(소유자 결정 2026-12-23). */
const PUBLIC_FUEL_STALE_AFTER_MS = 24 * 60 * 60 * 1000;

export type FuelPriceFreshness = {
  fuel_prices_stale?: boolean; fuel_prices_last_refreshed_at?: string | null; generated_at?: string;
};

/**
 * 서버의 `fuel_prices_stale`은 마지막 시도가 실패하기만 해도 참이다(관리 화면은 그대로 쓴다). 공개 화면은 그 가운데 마지막 성공이
 * 24시간을 넘은 것만 알린다. 나이는 방문자의 시계가 아니라 응답 시각으로 잰다. 마지막 성공 시각을 모르면 서버 판정을 따른다.
 */
export function publicFuelPricesStale(payload: FuelPriceFreshness): boolean | null {
  if (typeof payload.fuel_prices_stale !== "boolean") return null;
  if (!payload.fuel_prices_stale) return false;
  const refreshed = Date.parse(payload.fuel_prices_last_refreshed_at ?? "");
  if (!Number.isFinite(refreshed)) return true;
  const generated = Date.parse(payload.generated_at ?? "");
  return (Number.isFinite(generated) ? generated : Date.now()) - refreshed > PUBLIC_FUEL_STALE_AFTER_MS;
}
