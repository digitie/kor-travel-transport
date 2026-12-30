export const TRANSPORT_ENDPOINTS = [
  "transport/collector-status",
  "transport/providers",
  "transport/statistics",
  "transport/highways/traffic",
  "transport/highways/roads",
  "transport/highways/road-traffic",
  "transport/highways/incidents",
  "transport/fuel/stations",
  "transport/ev/stations",
  "transport/fuel/statistics",
  "transport/fuel/statistics/history",
  "transport/fuel/regions",
  "transport/features/places",
  "transport/parking-lots",
  "transport/mobility/parking",
  "transport/mobility/parking-live",
  "transport/mobility/ev",
  "transport/mobility/ferry",
  "transport/mobility/forecast",
  "transport/mobility/specs",
  "transport/mobility/shelters",

  "transport/bus/terminals",
  "transport/bus/timetable",
  "transport/bus/connections",
  "transport/ports/timetables",
  "transport/ferry/reference",
  "transport/rail/timetables",
  "transport/rail/stations",
  "transport/rail/departures",
  "transport/rail/general/catalog", "transport/rail/general/guide",
  "transport/rail/general/stations",
  "transport/rail/general/timetable",
  "airports",
  "flights/status",
  "parking/current",
  "parking/outlook",
  "dashboard/bootstrap",
  "dashboard/analytics",
  "admin/collector-status",
  "parking/analytics/timeseries",
] as const;

export function isAllowedTransportPath(path: string[]) {
  return TRANSPORT_ENDPOINTS.includes(path.join("/") as (typeof TRANSPORT_ENDPOINTS)[number]) || (path.length === 4 && path[0] === "transport" && path[1] === "ports" && /^[A-Za-z0-9_-]+$/.test(path[2]) && path[3] === "timetable")
    || (path.length === 5 && path[0] === "transport" && path[1] === "rail" && path[2] === "stations" && /^[1-9][0-9]*$/.test(path[3]) && path[4] === "timetable")
    || (path.length === 5 && path[0] === "transport" && path[1] === "fuel" && path[2] === "stations" && /^[1-9][0-9]*$/.test(path[3]) && path[4] === "price-history")
    || (path.length === 3 && path[0] === "transport" && path[1] === "parking-lots" && /^[1-9][0-9]*$/.test(path[2]));
}


export type AddressItem = {
  target_key: string; name?: string; status: string; stale: boolean;
  address?: { full?: string } | null; region?: { legal_code?: string; admin_code?: string } | null;
  provider?: string | null; resolved_at?: string | null; next_refresh_at?: string | null; error_code?: string | null;
};
export type AddressRefreshSummary = {
  total: number; due: number; failed: number; refresh_months: number;
  configured: boolean; auto_enabled: boolean; in_progress: boolean; manual_cycle: boolean;
  last_resolved_at: string | null; items: AddressItem[];
};
