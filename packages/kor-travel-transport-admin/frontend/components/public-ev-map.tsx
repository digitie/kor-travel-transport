"use client";

import { useEffect, useEffectEvent, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { LocateFixedIcon, MinusIcon, PlusIcon } from "lucide-react";
import { MercatorCoordinate, setWorkerUrl } from "maplibre-gl";
import { ClusterLayer, Marker, Popup, VWorldMapView, type MapLibreMap } from "vworld-map-web";
import { useBackDismiss } from "@kor-travel/ui/back-dismiss";
import { useClusterZoom, type ClusterZoomToken } from "@kor-travel/ui/cluster-zoom";
import { createMapStatusFallback, MapStatusOverlay, useMapBasemap } from "@kor-travel/ui/map-engine";
import { MapMarkerSkipLink, MapMarkerSkipTarget } from "@kor-travel/ui/map-marker-skip";
import { clusterCountLabel } from "@kor-travel/ui/map-markers";
import { focusClusterCanvas, MapOverlapPicker } from "@kor-travel/ui/map-presentation";
import { MapClusterMark, MapMark } from "@kor-travel/ui/map-shell";
import { requestUserPosition } from "@kor-travel/ui/user-position";
import { MAP_FALLBACK_IMAGE } from "@/lib/map-fallback";
import { openedSince, openWindows } from "@/lib/open-windows";
import { speedLabel, waitingText, type EvItem, type EvMap, type EvView } from "@/lib/public-ev";
import { vworldApiKey } from "@/lib/vworld-presentation";
import { movedByHand } from "@/lib/side-detail";
import { MapTrailSource } from "./map-trail";
import { MapMarkerButton, UserLocationMarker, useUncover } from "./map-overlays";
import { Bolts } from "./public-ev-parts";

setWorkerUrl("/maplibre/maplibre-gl-worker.mjs");
const KEY = vworldApiKey(process.env.NEXT_PUBLIC_VWORLD_API_KEY);
const SEARCH_HINT = "검색으로 충전소를 찾을 수 있습니다.";
const errorFallback = createMapStatusFallback({
  onFailure: ({ code }) => console.warn("[EvMap] 지도를 표시할 수 없습니다", code),
  copy: {
    "missing-api-key": { hint: `지도 배경을 열 수 없습니다. ${SEARCH_HINT}` },
    "webgl-unsupported": { hint: `브라우저의 그래픽 가속을 켜거나 다른 브라우저로 열어 주세요. ${SEARCH_HINT}` },
  },
});

/** 처음 자리는 서울시청이다. */
const START: [number, number] = [126.9775, 37.5685];
const MAX_ZOOM = 19;
/** 이보다 가까운 표식은 겹쳐 보여 묶는다. */
const OVERLAP_PX = 46;
/** 지도를 한 번 옮기라는 부탁. 부탁할 때마다 `turn`이 오른다. */
export type Camera = { turn: number; center: [number, number]; minZoom: number; byHand?: boolean };

/** 아래에서 `bottom`, 왼쪽에서 `left`만큼 가린 지도의 보이는 부분 가운데에 `center`가 오도록, 지도의 가운데가 될 자리. */
function shifted(center: [number, number], zoom: number, bottom: number, left: number): [number, number] {
  const point = MercatorCoordinate.fromLngLat(center);
  const pixel = 1 / (512 * 2 ** zoom);
  const { lng, lat } = new MercatorCoordinate(point.x - left / 2 * pixel, point.y + bottom / 2 * pixel).toLngLat();
  return [lng, lat];
}

function viewOf(map: MapLibreMap, bottom: number, left: number): EvView {
  const { clientWidth: width, clientHeight: height } = map.getContainer();
  const shown = Math.max(80, height - bottom);
  const from = map.unproject([0, 0]), to = map.unproject([width, shown]), center = map.unproject([(left + width) / 2, shown / 2]);
  return { west: from.lng, north: from.lat, east: to.lng, south: to.lat, zoom: map.getZoom(), center: [center.lng, center.lat] };
}

const calm = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** 뜬 지도를 들고, 보이는 범위를 알리고 카메라 부탁을 처리한다. */
function useMapLink({ listInset, coverInset, leftInset, camera, onView }: Pick<PublicEvMapProps, "listInset" | "coverInset" | "leftInset" | "camera" | "onView">) {
  const [map, setMap] = useState<MapLibreMap | null>(null);
  const placed = useRef(false);
  const done = useRef<number>(undefined);
  // 처음 자리는 한 번만 잡는다. 화면을 돌리거나 시트가 바뀌어도 보던 곳을 그대로 둔다.
  useEffect(() => {
    if (!map || placed.current) return;
    placed.current = true;
    const zoom = map.getContainer().clientWidth < 700 ? 13 : 14;
    map.jumpTo({ center: shifted(START, zoom, listInset, leftInset), zoom });
  }, [map, listInset, leftInset]);
  useEffect(() => {
    if (!map || !camera || done.current === camera.turn) return;
    const first = done.current === undefined;
    done.current = camera.turn;
    const zoom = Math.max(map.getZoom(), camera.minZoom);
    map.easeTo({ center: shifted(camera.center, zoom, coverInset, leftInset), zoom, animate: !first && !calm() }, { byHand: camera.byHand });
  }, [map, camera, coverInset, leftInset]);
  const report = useEffectEvent((of: MapLibreMap, bottom: number, left: number, byHand: boolean) => onView(viewOf(of, bottom, left), byHand));
  useEffect(() => {
    if (!map) return;
    const tell = (event?: object) => report(map, listInset, leftInset, event !== undefined && movedByHand(event));
    // 시트 높이가 바뀌면 지도가 그대로여도 보이는 범위가 달라진다. 자리를 잡은 다음 프레임에 알린다.
    const frame = requestAnimationFrame(() => tell());
    map.on("moveend", tell); map.on("resize", tell);
    return () => { cancelAnimationFrame(frame); map.off("moveend", tell); map.off("resize", tell); };
  }, [map, listInset, leftInset]);
  useEffect(() => {
    if (!map) return;
    // 배경의 채도를 낮춰 표식이 먼저 보이게 한다.
    const soften = () => { for (const layer of map.getStyle()?.layers ?? []) if (layer.type === "raster") map.setPaintProperty(layer.id, "raster-saturation", -.35); };
    map.on("style.load", soften); soften();
    // 화면 시험이 카메라를 확인할 수 있게 지도를 컨테이너에 매단다.
    const container = map.getContainer() as HTMLElement & { _maplibreMap?: MapLibreMap };
    container._maplibreMap = map;
    return () => { map.off("style.load", soften); delete container._maplibreMap; };
  }, [map]);
  useUncover(map, leftInset > 0);
  return { map, setMap };
}

const NOTICES = {
  denied: "내 위치를 알 수 없습니다. 브라우저의 위치 권한을 확인해 주세요.",
  unsupported: "이 브라우저에서는 내 위치를 쓸 수 없습니다.",
  insecure: "이 브라우저에서는 내 위치를 쓸 수 없습니다.",
  unavailable: "내 위치를 찾지 못했습니다. 잠시 후 다시 시도해 주세요.",
  timeout: "내 위치를 찾지 못했습니다. 잠시 후 다시 시도해 주세요.",
} as const;

function Locate({ map, scope, onLocate, say }: { map: MapLibreMap; scope: string } & Pick<PublicEvMapProps, "onLocate" | "say">) {
  const [busy, setBusy] = useState(false);
  const pending = useRef<AbortController | null>(null);
  // 지도를 옮기거나 다른 곳을 고르면 늦게 온 위치가 화면을 옮기지 않게 한다. 그사이 연 창보다 나중에 자리를 남기면 뒤로 가기가 창보다 지도를 먼저 되돌린다.
  useLayoutEffect(() => {
    const cancel = () => { pending.current?.abort(); };
    map.on("movestart", cancel);
    return () => { map.off("movestart", cancel); cancel(); };
  }, [map, scope]);
  const locate = async () => {
    if (pending.current) return;
    const controller = pending.current = new AbortController(), windows = openWindows();
    setBusy(true);
    const result = await requestUserPosition({ signal: controller.signal }).finally(() => { pending.current = null; setBusy(false); });
    if (!result.ok) {
      if (result.reason !== "cancelled") say(NOTICES[result.reason]);
      return;
    }
    const { longitude, latitude } = result.position.coords;
    if (longitude < 124 || longitude > 132 || latitude < 32 || latitude > 40) return say("국내에서만 위치를 표시할 수 있습니다.");
    if (!openedSince(windows)) onLocate([longitude, latitude]);
  };
  return <button type="button" className="map-round" aria-label="내 위치로" title="내 위치로" aria-busy={busy} onClick={() => void locate()}><LocateFixedIcon aria-hidden="true" /></button>;
}

/** 지도 단추. 휴대폰은 두 손가락으로 확대하므로 내 위치만 둔다(public-ev.css). */
function Tools({ map, scope, onLocate, say, leftInset }: Parameters<typeof Locate>[0] & { leftInset: number }) {
  // 상세 카드가 가리지 않은 부분의 가운데를 기준으로 확대한다.
  const zoom = (step: 1 | -1) => {
    const { clientWidth: width, clientHeight: height } = map.getContainer();
    map.easeTo({ zoom: map.getZoom() + step, around: map.unproject([(leftInset + width) / 2, height / 2]), animate: !calm() }, { byHand: true });
  };
  return <div className="kt-map-shell-locate ev-tools">
    <button type="button" className="map-round ev-zoom" aria-label="확대" title="확대" onClick={() => zoom(1)}><PlusIcon aria-hidden="true" /></button>
    <button type="button" className="map-round ev-zoom" aria-label="축소" title="축소" onClick={() => zoom(-1)}><MinusIcon aria-hidden="true" /></button>
    <Locate map={map} scope={scope} onLocate={onLocate} say={say} />
  </div>;
}

function Pin({ item, stale, chosen = false, onSelect }: { item: EvItem; stale: boolean; chosen?: boolean; onSelect: (item: EvItem) => void }) {
  return <MapMarkerButton lngLat={[item.longitude, item.latitude]} interactionId={"ev:" + item.station_id} className="ev-pin" zIndex={chosen ? 4 : 1} pressed={chosen}
    ariaLabel={`${item.name || item.station_id}, ${speedLabel(item.speed)}, ${waitingText(item, stale)}`} onClick={() => onSelect(item)}>
    <MapMark className="ev-mark" size={chosen ? "chosen" : undefined} color={`var(--ev-${item.speed ?? "unknown"})`} label={stale ? `${item.total}대` : `${item.available}/${item.total}`}>
      <span className="ev-bolts" data-speed={item.speed ?? "unknown"}><Bolts speed={item.speed} /></span>
    </MapMark>
  </MapMarkerButton>;
}

type Bunch = { center: [number, number]; count: number; zoom: number; items?: EvItem[] };
function BunchPin({ bunch, id, onOpen }: { bunch: Bunch; id: string; onOpen: (bunch: Bunch, element: HTMLElement) => void }) {
  return <Marker lngLat={bunch.center} isCluster zIndex={3} interactionId={id} ariaLabel={`${clusterCountLabel(bunch.count)} 묶음, ${bunch.items ? "눌러 고르기" : "눌러 확대"}`}
    onClick={(_event, _context, marker) => onOpen(bunch, marker.getElement())}><MapClusterMark count={bunch.count} /></Marker>;
}

export type PublicEvMapProps = {
  data: EvMap | null;
  /** 지금 묻는 조회와 그 답의 상태. 묶음을 확대한 결과를 읽어 줄 때 쓴다. */
  path: string | null;
  answer: "waiting" | "ready" | "failed";
  chosen: EvItem | null;
  chosenId?: string;
  stale: boolean;
  chosenStale: boolean;
  me: [number, number] | null;
  /** 아래에서 목록 시트와 상세 시트가 가린 높이. */
  listInset: number;
  coverInset: number;
  /** 목록 옆의 상세 카드가 왼쪽에서 가린 폭. */
  leftInset: number;
  camera: Camera | null;
  onView: (view: EvView, byHand: boolean) => void;
  onSelect: (item: EvItem) => void;
  /** 직전 위치 기록과, 지도를 옮기기 직전에 부르는 함수. */
  trail: Parameters<typeof MapTrailSource>[0]["trail"];
  onLeave: () => void;
  searching: boolean;
  listExpanded: boolean;
  onLocate: (center: [number, number]) => void;
  say: (text: string) => void;
};

/** 확대한 뒤의 조회가 끝나면 무엇이 보이는지 읽어 준다. */
function useZoomResult(map: MapLibreMap | null, scope: string, path: string | null, answer: PublicEvMapProps["answer"]) {
  const { status, begin, token, settle, cancel } = useClusterZoom(scope);
  const asked = useRef<ClusterZoomToken | null>(null);
  useLayoutEffect(() => { asked.current = map && path ? token(map) : null; }, [map, path, token]);
  useLayoutEffect(() => {
    if (answer === "waiting" || !asked.current) return;
    (answer === "ready" ? settle : cancel)(asked.current);
    asked.current = null;
  }, [answer, path, settle, cancel]);
  return { status, begin };
}

type Overlap = { center: [number, number]; items: EvItem[]; opener: HTMLElement; picked?: { id: string; searching: boolean } };

/** 겹친 충전소를 고르는 풍선. 고른 곳의 상세를 보는 동안 숨겼다가 닫으면 다시 보인다. */
function useOverlap(chosenId: string | undefined, searching: boolean) {
  const picker = useRef<HTMLDivElement>(null);
  const [overlap, setOverlap] = useState<Overlap | null>(null);
  const picked = overlap?.picked;
  // 다른 충전소를 고르거나 새로 검색하면 돌아갈 풍선이 아니다.
  if (picked && (chosenId ? chosenId !== picked.id : searching && !picked.searching)) setOverlap(null);
  const shown = overlap && !(picked && chosenId === picked.id) ? overlap : null;
  const close = () => {
    const opener = overlap?.opener;
    (opener?.isConnected ? opener : document.querySelector<HTMLElement>(".kt-map-shell-map"))?.focus({ preventScroll: true });
    setOverlap(null);
  };
  useBackDismiss({ open: shown !== null, onDismiss: close });
  const back = shown?.picked?.id;
  useEffect(() => {
    if (!back) return;
    const frame = requestAnimationFrame(() => picker.current?.querySelector<HTMLElement>(`[data-station="${CSS.escape(back)}"]`)?.closest("button")?.focus({ preventScroll: true }));
    return () => cancelAnimationFrame(frame);
  }, [back]);
  return {
    picker, shown, close, clear: () => setOverlap(null),
    show: (next: Overlap) => { setOverlap(next); requestAnimationFrame(() => picker.current?.querySelector("button")?.focus()); },
    pick: (item: EvItem) => setOverlap(last => last && { ...last, picked: { id: item.station_id, searching } }),
  };
}

export default function PublicEvMap({ data, path, answer, chosen, chosenId, stale, chosenStale, me, listInset, coverInset, leftInset, camera, onView, onSelect, trail, onLeave, searching, listExpanded, onLocate, say }: PublicEvMapProps) {
  const basemap = useMapBasemap();
  const skipId = useId();
  const overlap = useOverlap(chosenId, searching);
  const { map, setMap } = useMapLink({ listInset, coverInset, leftInset, camera, onView });
  const { status, begin } = useZoomResult(map, chosenId ?? "", path, answer);

  const pick = (item: EvItem) => { overlap.clear(); onSelect(item); };
  const open = ({ center, zoom, items }: Bunch, element: HTMLElement) => {
    if (items) {
      overlap.show({ center, items, opener: element });
      return;
    }
    if (!map) return;
    onLeave();
    const target = { center: shifted(center, zoom, coverInset, leftInset), zoom };
    focusClusterCanvas(element, map.getCanvas());
    begin(map, target);
    map.easeTo({ ...target, animate: !calm() }, { byHand: true });
  };

  const points = useMemo(() => (data?.items ?? []).flatMap(item =>
    item.station_id === chosenId ? [] : [{ id: item.station_id, lngLat: [item.longitude, item.latitude] as [number, number], item }]), [data, chosenId]);

  return <div className="kt-map-shell-map" role="region" aria-label="충전소 지도" tabIndex={-1}>
    <MapMarkerSkipLink targetId={skipId} label="지도 건너뛰기" />
    <VWorldMapView apiKey={KEY} center={START} zoom={13} minZoom={5} maxZoom={MAX_ZOOM} className="ev-canvas" {...basemap.mapProps} onLoad={setMap}
      navigation={false} geolocate={false} scale loadTimeoutMs={15_000} loadingSkeleton={<MapStatusOverlay state="loading" />}
      errorFallback={errorFallback} unsupportedTileFallback={{ imageUrl: MAP_FALLBACK_IMAGE }}>
      <ClusterLayer points={points} radius={OVERLAP_PX} maxZoom={MAX_ZOOM}
        renderCluster={(group, count, index) => {
          const cluster = group.properties.cluster_id;
          if (cluster === undefined) return null;
          const zoom = index.getClusterExpansionZoom(cluster);
          // 가장 크게 봐도 겹치는 곳은 목록으로 고른다.
          const items = zoom > MAX_ZOOM ? index.getLeaves(cluster, Infinity).map(leaf => (leaf.properties as unknown as { item: EvItem }).item) : undefined;
          return <BunchPin id={`ev-group:${cluster}`} bunch={{ center: group.geometry.coordinates, count, zoom, items }} onOpen={open} />;
        }}
        renderMarker={point => <Pin item={point.item as EvItem} stale={stale} onSelect={pick} />} />
      {data?.clusters.map(({ longitude, latitude, count }) => <BunchPin key={`${longitude},${latitude}`} id={`ev-cluster:${longitude},${latitude}`}
        bunch={{ center: [longitude, latitude], count, zoom: Math.min(MAX_ZOOM, (map?.getZoom() ?? 13) + 2) }} onOpen={open} />)}
      {chosen ? <Pin item={chosen} stale={chosenStale} chosen onSelect={pick} /> : null}
      <MapTrailSource trail={trail} />
      <UserLocationMarker position={me ?? undefined} />
      {overlap.shown ? <Popup lngLat={overlap.shown.center} closeButton closeOnClick={false} maxWidth="260px" className="map-overlap-popup" onClose={overlap.close}>
        <section aria-label="겹친 충전소 고르기">
          <MapOverlapPicker items={overlap.shown.items} itemKey={item => item.station_id} onSelect={item => { overlap.pick(item); onSelect(item); }} onDismiss={overlap.close} listRef={overlap.picker} title="겹친 충전소"
            popupRoot={panel => panel.closest<HTMLElement>(".maplibregl-popup")} renderItem={item => <span data-station={item.station_id}>{item.name || item.station_id}</span>} />
        </section>
      </Popup> : null}
    </VWorldMapView>
    <MapMarkerSkipTarget id={skipId} />
    {map ? <Tools map={map} leftInset={leftInset} scope={[chosenId, searching, listExpanded, overlap.shown !== null].join()} onLocate={onLocate} say={say} /> : null}
    {basemap.notice}
    {status}
  </div>;
}
