import { z } from "zod";
import { publicFuelGet } from "./public-fuel";

const nearbyStation = z.object({
  station_key: z.string().min(1),
  name: z.string(), address: z.string().nullable(), longitude: z.number(), latitude: z.number(),
  price: z.number().positive(), distance_m: z.number().nonnegative(),
});

const nearbyResponse = z.object({
  collection: z.object({ status: z.enum(["ready", "unavailable"]), stale: z.boolean() }),
  products: z.array(z.object({ product_code: z.string(), ranked_stations: z.array(nearbyStation).max(10) })),
});
export type NearbyStation = z.infer<typeof nearbyStation>;

export async function loadNearbyFuel([longitude, latitude]: [number, number], product: string, signal: AbortSignal) {
  const query = new URLSearchParams({ longitude: String(longitude), latitude: String(latitude), product_code: product });
  const response = nearbyResponse.parse(await publicFuelGet<unknown>(`fuel/nearby?${query}`, signal));
  const group = response.products.find(row => row.product_code === product);
  if (response.collection.status !== "ready" || !group) throw new Error("주변 가격 정보를 아직 사용할 수 없습니다.");
  return { stations: group.ranked_stations, stale: response.collection.stale };
}
