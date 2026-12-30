export type MetroDeparture = { train_number: string | null; departure_time: string | null; arrival_time: string | null; origin_name: string | null; destination_name: string | null };
export type MetroTimetable = { place_id: number | null; code_id?: number | null; station_name: string; line_name: string | null; status: "stored" | "unlinked" | "not_collected" | "day_unresolved"; collected_at: string | null; stale: boolean; served_day_code?: "7" | "8" | "9" | null; day_fallback?: "saturday_uses_holiday" | null; collection_status?: "pending" | "stored" | "no_data" | "error" | null; last_attempt_at?: string | null; source_name?: string | null; time_precision?: "minute" | null; items: MetroDeparture[] };
export type MetroTimetableResponse = { generated_at: string; day_code: "7" | "8" | "9" | null; basis: "calendar" | "selected_period" | "calendar_unavailable" | "overnight_unresolved"; items: MetroTimetable[] };
export const holidayNotice = "토요일 자료가 없어 휴일 시간표를 참고용으로 표시합니다. 실제 운행 시각은 다를 수 있습니다.";
export const dayNames = { "7": "토요일", "8": "평일", "9": "휴일" };
export function clockSeconds(value: string | null) {
  if (!value) return null;
  const match = /^([0-2][0-9])([0-5][0-9])([0-5][0-9])$/.exec(value) ?? /^([0-2][0-9]):([0-5][0-9])$/.exec(value);
  return match ? Number(match[1]) * 3600 + Number(match[2]) * 60 + Number(match[3] ?? 0) : null;
}
export function metroDestinationGroups(table: MetroTimetable) {
  const groups = new Map<string, {name: string; arrivalOnly: boolean; rows: MetroDeparture[]}>();
  for (const row of table.items) {
    const name = row.destination_name || "행선지 미제공";
    // 종착 열차가 같은 행선지의 첫 출발·막차를 바꾸지 않도록 구분한다.
    const arrivalOnly = !row.departure_time && Boolean(row.arrival_time);
    const key = JSON.stringify([name, arrivalOnly]);
    const group = groups.get(key);
    if (group) group.rows.push(row);
    else groups.set(key, {name, arrivalOnly, rows: [row]});
  }
  return [...groups].map(([key, {name, arrivalOnly, rows}]) => ({key, name, arrivalOnly,
    rows: rows.sort((a,b) => (clockSeconds(a.departure_time || a.arrival_time) ?? Infinity) - (clockSeconds(b.departure_time || b.arrival_time) ?? Infinity))}));
}

