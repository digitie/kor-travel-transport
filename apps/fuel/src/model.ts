import { parseSharedStation } from "@web/lib/fuel-station-share";
import {
  parseStatisticsView,
  mapProductFromSearch,
} from "@web/lib/public-fuel-statistics";
import {
  publicFuelFilterQuery,
  parsePublicFuelFilters,
  type PublicFuelFilters,
} from "@web/lib/public-fuel-filters";
import { FUEL_CHART_ORDER } from "@web/lib/fuel-chart-model";
import type { FuelRankingViewport } from "@web/lib/fuel-viewport-ranking";
import type { Place } from "@web/lib/journey";
import type { ViewportData } from "./ViewportStats";
import type { RegionPrice } from "./viewport/model";
export type Coord = [number, number];
export type Camera = FuelRankingViewport & { zoom: number };
export type StationRef = { id: number; coordinate: Coord };
export type Result = ViewportData & {
  items: Place[];
  total: number;
  clustered?: boolean;
  truncated?: boolean;
  generated_at?: string;
  clusters?: { latitude: number; longitude: number; count: number }[];
  fuel_regions?: (RegionPrice & { latitude: number; longitude: number })[];
};
export const defaultCamera: Camera = {
  center: [127.0977, 37.322],
  zoom: 13,
  bounds: { west: 127.076, east: 127.12, south: 37.296, north: 37.348 },
};
export function parseLink(url: string) {
  try {
    const u = new URL(url);
    if (
      u.origin !== "https://fuel.digitie.mywire.org" ||
      u.username ||
      u.password
    )
      return null;
    if (["/statistics", "/public/fuel/statistics"].includes(u.pathname))
      return {
        kind: "stats" as const,
        view: parseStatisticsView(u.searchParams),
      };
    if (!["/", "/public/fuel"].includes(u.pathname)) return null;
    if (u.searchParams.has("station")) {
      const s = parseSharedStation(u.searchParams);
      return s
        ? {
            kind: "station" as const,
            product: s.product,
            station: {
              id: Number(s.station),
              coordinate: [s.longitude, s.latitude] as Coord,
            },
          }
        : null;
    }
    return {
      kind: "map" as const,
      product: mapProductFromSearch(u.searchParams),
    };
  } catch {
    return null;
  }
}
export function preferences(raw: string | null) {
  let obj:
    { products?: unknown; filters?: unknown; sorted?: unknown } | undefined;
  try {
    obj = JSON.parse(raw ?? "{}");
  } catch {}
  return {
    products: FUEL_CHART_ORDER.filter(
      (code) => Array.isArray(obj?.products) && obj.products.includes(code),
    ),
    filters: parsePublicFuelFilters(JSON.stringify(obj?.filters ?? {})),
    sorted: obj?.sorted !== false,
  };
}
export function boundsOf({ bounds: { west, east, north, south } }: Camera) {
  return {
    min_longitude: Math.max(124, west),
    max_longitude: Math.min(132, east),
    min_latitude: Math.max(32, south),
    max_latitude: Math.min(39.5, north),
  };
}
export function placesPath(
  camera: Camera,
  products: string[],
  filters: PublicFuelFilters,
) {
  const b = boundsOf(camera);
  const p = new URLSearchParams({
    kind: "fuel_station",
    limit: "900",
    zoom: String(Math.floor(Math.min(19, Math.max(5, camera.zoom)))),
    include_sources: "false",
    include_fuel_statistics: "true",
    include_viewport_sigungu: "true",
    min_lon: b.min_longitude.toFixed(5),
    max_lon: b.max_longitude.toFixed(5),
    min_lat: b.min_latitude.toFixed(5),
    max_lat: b.max_latitude.toFixed(5),
    center_lon: camera.center[0].toFixed(5),
    center_lat: camera.center[1].toFixed(5),
  });
  if (products.length) p.set("product_codes", products.join(","));
  const query = publicFuelFilterQuery(filters, products);
  return "features/places?" + p.toString() + (query ? "&" + query : "");
}
