// 공개 앱의 실제 호출만 지정한다. 원본 이력과 transport/*에 이 증명을 붙이지 않는다.
export const parkingQueries = new Map<string, ReadonlySet<string>>([
  ["v1/dashboard/bootstrap", new Set<string>(["airport_code"])],
  ["v1/admin/collector-status", new Set<string>([])],
  ["v1/dashboard/analytics", new Set<string>(["airport_code", "parking_lot_id"])],
  ["v1/flights/status", new Set<string>(["airport_code"])],
  ["v1/parking/analytics/timeseries", new Set<string>([
    "airport_code", "parking_lot_id", "days", "interval_minutes", "future_hours", "start_date", "end_date",
  ])],
  ["v1/fees/calculate", new Set<string>([])],
]);

export function parkingMethod(path: string) {
  if (path === "health") return "GET";
  if (!parkingQueries.has(path)) return null;
  return path === "v1/fees/calculate" ? "POST" : "GET";
}
