import { overlapping } from "./model";
import { memo, useRef, useEffect, useState, type RefObject } from "react";
import { logos } from "./logos";
import { Image, View, Text, useColorScheme } from "react-native";
import {
  AdminBoundaryLayer,
  Marker,
  VWorldMapView,
  type VWorldMapHandle,
  type AdminBoundaryFeatureCollection,
} from "vworld-map-rn";
import type { CameraState } from "vworld-map-core";
import { useQuery } from "@tanstack/react-query";
import { shortFuelProductLabel } from "@web/lib/transport-presentation";
import { hasCoordinates, hasFuelPrice } from "@web/lib/journey";
import { fuelBrand } from "@web/lib/fuel-brands";
import type { NearbyStation } from "@web/lib/fuel-viewport-ranking";
import type { Camera, StationRef, Result, Coord } from "./model";
import type { Region } from "./Filters";
import { get } from "./api";
import { useColors } from "./ui";

const key = process.env.EXPO_PUBLIC_VWORLD_API_KEY ?? "";
const extent = { ne: [132, 39.5] as Coord, sw: [124, 32] as Coord };
export type MapKind =
  "auto" | "base" | "midnight" | "satellite" | "hybrid" | "gray";
type Props = {
  map: RefObject<VWorldMapHandle | null>;
  initial: Camera;
  data?: Result;
  retained?: Result["items"];
  ranked: NearbyStation[];
  rankingProduct: string;
  products: string[];
  current?: Coord;
  type: MapKind;
  region: Region | null;
  onChange: (v: Camera) => void;
  onPress: (s: StationRef[]) => void;
  onNavigate: () => void;
  onError: () => void;
  selected?: StationRef;
};
function Boundary({ region }: { region: Region }) {
  const { sido_value, sigungu_value } = region;
  const query = useQuery({
    queryKey: ["boundary", sido_value, sigungu_value],
    queryFn: ({ signal }) =>
      get<{
        boundary: { code: string; data: AdminBoundaryFeatureCollection } | null;
      }>(
        "fuel/region-boundary?" +
          new URLSearchParams({ sido_value, sigungu_value }),
        signal,
      ),
  });
  const b = query.data?.boundary;
  return b?.data?.features?.[0]?.properties?.__vworld_code === b?.code && b ? (
    <AdminBoundaryLayer
      id="fuel-boundary"
      level="sigg"
      selectedCode={b.code}
      data={b.data}
      selectedFillColor="rgba(31,135,104,.13)"
      selectedLineWidth={3}
    />
  ) : null;
}
export const MapCanvas = memo(function MapCanvas({
  map,
  initial,
  data,
  retained,
  ranked,
  rankingProduct,
  products,
  current,
  type,
  region,
  onChange,
  onNavigate,
  onPress,
  onError,
  selected,
}: Props) {
  const c = useColors(),
    dark = useColorScheme() === "dark";
  const camera = useRef(initial),
    timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );
  function move(v: CameraState) {
    if (!v.bounds) return;
    const { sw, ne } = v.bounds;
    const next = {
      center: v.center,
      zoom: v.zoom,
      bounds: { west: sw[0], south: sw[1], east: ne[0], north: ne[1] },
    };
    camera.current = next;
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => onChange(next), 240);
  }
  function zoom(center: Coord, z: number) {
    onNavigate();
    map.current?.flyTo({ center, zoom: Math.min(z, 19), durationMs: 200 });
  }
  const ids = new Set(ranked.map((p) => Number(p.station_key)));
  const points = (data?.items ?? retained ?? [])
    .filter(hasCoordinates)
    .filter((p) => !ids.has(p.id));
  const markers: StationRef[] = [
    ...points.map((p) => ({
      id: p.id,
      name: p.name,
      coordinate: [p.longitude!, p.latitude!] as Coord,
    })),
    ...ranked.map((p) => ({
      id: Number(p.station_key),
      name: p.name,
      coordinate: [p.longitude, p.latitude] as Coord,
    })),
  ];
  function choose(coord: Coord) {
    onPress(overlapping(markers, coord, camera.current.zoom));
  }
  const best = new Map(
    data?.fuel_statistics?.map((row) => [row.product_code, row.minimum_price]),
  );
  const regions = new Map<
    string,
    { label: string; coord: Coord; lines: string[] }
  >();
  for (const row of data?.fuel_regions ?? []) {
    if (products.length && !products.includes(row.product_code)) continue;
    const entry = regions.get(row.region_key) ?? {
      label: row.label,
      coord: [row.longitude, row.latitude] as Coord,
      lines: [] as string[],
    };
    entry.lines.push(
      (products.length === 1
        ? ""
        : shortFuelProductLabel(row.product_code) + " ") +
        Math.round(row.average_price).toLocaleString("ko-KR"),
    );
    regions.set(row.region_key, entry);
  }
  return (
    <VWorldMapView
      ref={map}
      apiKey={key}
      initialCenter={initial.center}
      initialZoom={initial.zoom}
      minZoom={5}
      maxZoom={19}
      maxBounds={extent}
      mapType={type === "auto" ? (dark ? "midnight" : "base") : type}
      onCameraChanged={move}
      onError={onError}
      style={{ flex: 1 }}
    >
      {region?.sigungu_value ? <Boundary region={region} /> : null}
      {current ? (
        <Marker id="me" lngLat={current} zIndex={80} ariaLabel="내 위치">
          <View
            style={{
              width: 24,
              height: 24,
              borderRadius: 12,
              borderWidth: 4,
              borderColor: "white",
              backgroundColor: "#146eff",
              elevation: 5,
            }}
          />
        </Marker>
      ) : null}
      {[...regions].map(([id, r]) => (
        <Marker
          key={"r" + id}
          id={"r" + id}
          lngLat={r.coord}
          ariaLabel={r.label + " 평균가 확대"}
          onPress={() => zoom(r.coord, camera.current.zoom < 8 ? 8 : 11)}
        >
          <View
            style={{
              borderRadius: 14,
              padding: 7,
              backgroundColor: c.surface,
              elevation: 3,
            }}
          >
            <Text style={{ color: c.primary, fontSize: 13, fontWeight: "900" }}>
              {r.label}
            </Text>
            <Text style={{ fontSize: 12, color: c.text }}>
              {r.lines.join("\n")}
            </Text>
          </View>
        </Marker>
      ))}
      {!regions.size &&
        (data?.clusters ?? []).map((p, i) => (
          <Marker
            key={"c" + i}
            id={"c" + i}
            lngLat={[p.longitude, p.latitude]}
            ariaLabel={p.count + "곳 확대"}
            onPress={() =>
              zoom(
                [p.longitude, p.latitude],
                Math.max(13, camera.current.zoom + 2),
              )
            }
          >
            <View
              style={{
                padding: 11,
                borderRadius: 28,
                minWidth: 48,
                minHeight: 48,
                justifyContent: "center",
                backgroundColor: c.primary,
                borderWidth: 2,
                borderColor: c.surface,
              }}
            >
              <Text
                style={{
                  fontWeight: "800",
                  color: c.onPrimary,
                  textAlign: "center",
                }}
              >
                {p.count}
              </Text>
            </View>
          </Marker>
        ))}
      {ranked.map((p) => (
        <Marker
          key={"rank" + p.station_key}
          id={"rank" + p.station_key}
          lngLat={[p.longitude, p.latitude]}
          ariaLabel={p.name + " " + p.price + "원"}
          onPress={() => choose([p.longitude, p.latitude])}
        >
          <View
            style={{ minWidth: 48, minHeight: 48, justifyContent: "center" }}
          >
            <View
              style={{
                borderRadius: 12,
                padding: 7,
                elevation: 3,
                backgroundColor: c.surface,
              }}
            >
              <Text style={{ fontSize: 13, fontWeight: "800", color: c.text }}>
                {products.length !== 1
                  ? shortFuelProductLabel(rankingProduct) + " "
                  : ""}
                {p.price.toLocaleString("ko-KR")}
              </Text>
            </View>
          </View>
        </Marker>
      ))}
      {points.map((p) => {
        const prices = p.prices.filter(
          (row) =>
            hasFuelPrice(row) &&
            (!products.length || products.includes(row.product_code)),
        );
        const hot = prices.some((r) => r.price === best.get(r.product_code));
        const label = prices
          .map(
            (r) =>
              (products.length === 1
                ? ""
                : shortFuelProductLabel(r.product_code) + " ") +
              r.price!.toLocaleString("ko-KR"),
          )
          .join("\n");
        const coord: Coord = [p.longitude!, p.latitude!];
        const info = fuelBrand(p.brand_code, p.brand_name);
        const logo = logos[info.code === "RTE" ? "RTO" : info.code];
        const brand = info.name
          .replace("현대오일뱅크", "현대")
          .replace("SK에너지", "SK")
          .replace("GS칼텍스", "GS");
        const focus = selected?.id === p.id;
        return (
          <Marker
            id={"s" + p.id}
            key={p.id}
            lngLat={coord}
            zIndex={focus ? 50 : hot ? 12 : 2}
            ariaLabel={info.name + " " + p.name + " " + label}
            onPress={() => choose(coord)}
          >
            <View style={{ minHeight: 48, justifyContent: "center" }}>
              <View
                style={{
                  paddingHorizontal: 7,
                  paddingVertical: 4,
                  borderRadius: 12,
                  elevation: 4,
                  borderWidth: 1.5,
                  borderColor: hot ? "#008965" : c.line,
                  backgroundColor: focus
                    ? "#ffd16f"
                    : hot
                      ? "#c2fa65"
                      : c.surface,
                }}
              >
                <View
                  style={{ flexDirection: "row", alignItems: "center", gap: 3 }}
                >
                  {logo != null && (
                    <Image
                      source={logo}
                      resizeMode="contain"
                      style={{
                        width: 21,
                        height: 15,
                        borderRadius: 4,
                        backgroundColor: "white",
                      }}
                    />
                  )}
                  <Text
                    numberOfLines={1}
                    style={{
                      color: focus || hot ? "#004c40" : c.muted,
                      fontSize: 12,
                      fontWeight: "800",
                      maxWidth: 84,
                    }}
                  >
                    {hot ? "★ " : ""}
                    {brand}
                  </Text>
                </View>
                <Text
                  style={{
                    color: focus || hot ? "#102b20" : c.text,
                    fontSize: 13,
                    fontWeight: "800",
                  }}
                >
                  {label || "—"}
                </Text>
              </View>
            </View>
          </Marker>
        );
      })}
    </VWorldMapView>
  );
});
