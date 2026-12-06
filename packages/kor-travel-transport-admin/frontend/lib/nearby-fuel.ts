import { z } from "zod";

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
  const upstream = await fetch("/api/public/fuel/nearby", {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ longitude, latitude, product_code: product }),
    credentials: "omit", cache: "no-store", signal,
  });
  if (!upstream.ok) throw new Error(upstream.status === 429 || upstream.status === 503
    ? "주변 최저가 조회가 혼잡합니다. 잠시 뒤 다시 찾아주세요." : "주변 주유소 가격을 불러오지 못했습니다.");
  const response = nearbyResponse.parse(await upstream.json());
  const group = response.products.find(row => row.product_code === product);
  if (response.collection.status !== "ready" || !group) throw new Error("주변 가격 정보를 아직 사용할 수 없습니다.");
  return { stations: group.ranked_stations, stale: response.collection.stale };
}
