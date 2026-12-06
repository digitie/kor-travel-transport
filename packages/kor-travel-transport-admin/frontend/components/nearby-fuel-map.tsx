"use client";

import { useState } from "react";
import { setWorkerUrl } from "maplibre-gl";
import { VWorldMapView } from "vworld-map-web";
import { MAP_FALLBACK_IMAGE } from "@/lib/map-fallback";
import { vworldApiKey } from "@/lib/vworld-presentation";
import {
  FitBoundsRequest, MapMarkerButton, MapUnavailable, UserLocationMarker,
  useVWorldBasemapHealth, ZoomButtons, type BoundsTarget,
} from "./map-overlays";

setWorkerUrl("/maplibre/maplibre-gl-worker.mjs");
const apiKey = vworldApiKey(process.env.NEXT_PUBLIC_VWORLD_API_KEY);

type NearbyFuelMapProps = {
  origin: [number, number];
  stations: { station_key: string; name: string; longitude: number; latitude: number; price: number }[];
  selectedId: string | null;
  onSelect: (id: string) => void;
};

export function NearbyFuelMap({ origin, stations, selectedId, onSelect }: NearbyFuelMapProps) {
  const [initialCenter] = useState(origin);
  const basemap = useVWorldBasemapHealth();
  const [lng, lat] = origin;
  const bounds: BoundsTarget["bounds"] = [lng, lat, lng, lat];
  for (const { longitude, latitude } of stations) {
    bounds[0] = Math.min(bounds[0], longitude);
    bounds[1] = Math.min(bounds[1], latitude);
    bounds[2] = Math.max(bounds[2], longitude);
    bounds[3] = Math.max(bounds[3], latitude);
  }

  return (
    <div className="relative h-[100svh] max-h-full min-h-0 w-full overflow-hidden" role="region" aria-label="내 주변 주유소 지도">
      <VWorldMapView
        apiKey={apiKey} center={initialCenter} zoom={14} minZoom={5} layerType="Base"
        navigation={false} geolocate={false} scale
        loadingSkeleton={<p className="absolute inset-0 grid place-items-center bg-surface-subtle" role="status">지도를 준비하는 중입니다…</p>}
        fallback={(info) => <MapUnavailable info={info} />}
        unsupportedTileFallback={{ imageUrl: MAP_FALLBACK_IMAGE }}
        transformRequest={basemap.transformRequest} onError={basemap.onError} onIdle={basemap.onIdle}
      >
        <ZoomButtons />
        <FitBoundsRequest target={{ bounds, id: bounds.join(",") }} />
        <UserLocationMarker position={origin} />
        {stations.map((station, index) => {
          const rank = index + 1;
          const price = station.price.toLocaleString("ko-KR");
          const label = `${rank}위 ${station.name}, ${price}원`;
          const selected = station.station_key === selectedId;
          return (
            <MapMarkerButton
              key={station.station_key} lngLat={[station.longitude, station.latitude]}
              interactionId={`fuel-station:${station.station_key}`} ariaLabel={label} title={label}
              className="rounded-full focus-visible:outline-2 focus-visible:outline-focus"
              pressed={selected} zIndex={selected ? 4 : 1} onClick={() => onSelect(station.station_key)}
            >
              <span className={`flex min-h-7 items-center gap-1 whitespace-nowrap rounded-full border-2 px-2 text-xs font-bold shadow-elevated ${selected ? "border-brand bg-brand text-brand-foreground ring-2 ring-focus" : "border-brand bg-card text-foreground"}`}>
                <span>{rank}위</span><span>{price}원</span>
              </span>
            </MapMarkerButton>
          );
        })}
      </VWorldMapView>
      {basemap.basemapFailed && (
        <p role="status" className="pointer-events-none absolute inset-x-2 top-2 mx-auto w-fit rounded bg-card px-2 py-1 text-sm shadow-elevated">
          지도 타일 오류 · 목록 보기
        </p>
      )}
    </div>
  );
}
