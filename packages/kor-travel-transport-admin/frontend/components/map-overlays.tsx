// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Youn-sok Choi (digitie)
"use client";

// 교통 지도가 `digitie/maplibre-vworld-react`(`vworld-map-web`, vendor tarball)의 지도 위에 얹는 부품.
// 지도 엔진·VWorld 타일 protocol·타일 대체 이미지·초기화 실패 대체는 라이브러리가 맡는다
// (`VWorldMapView`의 `unsupportedTileFallback`·`fallback`). 여기에는 라이브러리 API로 표현하지 못하는
// 교통 지도 고유의 겉모양과 접근성만 둔다.
// - 마커 겉모양: Map 공용 `@kor-travel-map/map-marker-react`(vendored)의 maki 배지와 Common 규격의 묶음 원.
//   라이브러리 `Marker`의 children으로 그린다.
// - `aria-pressed`·포인터 통과: 라이브러리 `Marker`에 prop이 없어 마커 요소에 직접 단다.
// - 카메라 요청: 라이브러리 `cameraTarget`은 값으로 비교해 같은 장소를 다시 눌러도 움직이지 않는다.
//   요청 정체(id)로 비교하도록 `useMap()`으로 직접 옮긴다.
// - 확대/축소 버튼: 라이브러리 `navigation`은 나침반이 붙는다. Map과 같이 나침반 없이 단다.
// - 겹친 지점 팝업 Escape: 라이브러리 `Popup`에 없어 문서 keydown으로 닫는다.
// - 타일 실패: 타일 하나의 실패는 라이브러리 protocol이 대체 이미지로 메운다. 한 번의 그리기(idle)에서
//   요청한 VWorld 타일이 모두 실패했을 때만 배경지도를 불러오지 못한 것으로 본다.

import * as maplibregl from "maplibre-gl";
import {
  isVWorldTileError, Marker, Popup, redactVWorldUrl, useMap,
  type MapErrorEvent, type RequestTransformFunction, type VWorldMapFallbackInfo,
} from "vworld-map-web";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { createMarkerElement } from "@/lib/vendor/map-marker-react";
import { MAP_MARKERS, clusterBubbleFontSize, clusterBubbleText } from "@kor-travel/ui/map-markers";

import { redactVWorldText } from "@/lib/vworld-presentation";

/** Map `SELECTED_OUTLINE` — 선택 강조는 불투명 focus 토큰 outline이다. */
const SELECTED_OUTLINE = "3px solid var(--focus)";

type MapMarkerButtonProps = {
  lngLat: [number, number];
  ariaLabel: string;
  interactionId: string;
  className: string;
  title?: string;
  zIndex?: number;
  isCluster?: boolean;
  /** 위에 그리되 마우스·터치는 아래 마커로 통과시킨다(키보드로는 그대로 고른다). */
  passThrough?: boolean;
  /** 선택 상태를 `aria-pressed`로 알린다. 생략하면 토글 버튼이 아니다(묶음). */
  pressed?: boolean;
  /** 누른 마커 요소를 넘긴다(팝업을 닫을 때 그 자리로 포커스를 돌려주는 데 쓴다). */
  onClick: (element: HTMLElement) => void;
  children: ReactNode;
};

/** 마커 요소의 z-index를 `wanted`로 고정한다. 바뀔 때마다 되돌리고, 돌려준 함수로 감시를 멈춘다. */
function pinZIndex(host: HTMLElement, wanted: string): () => void {
  const restore = () => { if (host.style.zIndex !== wanted) host.style.zIndex = wanted; };
  restore();
  const observer = new MutationObserver(restore);
  observer.observe(host, { attributes: true, attributeFilter: ["style"] });
  return () => observer.disconnect();
}

/**
 * 라이브러리 `Marker`(role=button, Enter·Space, interactionId)에 교통 지도 접근성을 더한다.
 * 라이브러리는 children을 `마커 요소 > div > children`으로 portal한다. 마커 요소는 MapLibre가 쓰기 전에
 * 이미 정해지므로(같은 div가 `new Marker({ element })`로 넘어간다) 두 단계 위가 마커 요소다.
 */
export function MapMarkerButton({ lngLat, ariaLabel, interactionId, className, title, zIndex, isCluster, passThrough = false, pressed, onClick, children }: MapMarkerButtonProps) {
  const contentRef = useRef<HTMLSpanElement | null>(null);
  useLayoutEffect(() => {
    const host = contentRef.current?.parentElement?.parentElement;
    if (!host) return;
    if (pressed === undefined) host.removeAttribute("aria-pressed");
    else host.setAttribute("aria-pressed", String(pressed));
    host.style.pointerEvents = passThrough ? "none" : "";
  }, [pressed, passThrough]);
  // 쌓임 순서는 prop이 정한다(선택 4 > 묶음 3 > 일반). 라이브러리 Marker는 누른 마커를 전역 카운터(1001+)로 올리고
  // zIndex prop이 바뀔 때까지 그 값을 다시 칠한다. 그러면 겹친 지점 팝업을 연 묶음 원이 그 자리에서 고른 선택
  // 마커를 덮는다. 마커 요소의 z-index가 prop과 달라질 때마다(클릭·라이브러리 상태 effect) prop 값으로 되돌린다.
  useLayoutEffect(() => {
    const host = contentRef.current?.parentElement?.parentElement;
    if (!host) return;
    return pinZIndex(host, zIndex === undefined ? "" : String(zIndex));
  }, [zIndex]);
  return <Marker lngLat={lngLat} ariaLabel={ariaLabel} interactionId={interactionId} className={className} zIndex={zIndex} isCluster={isCluster}
    onClick={(_event, _context, marker) => onClick(marker.getElement())}>
    <span ref={contentRef} className="flex items-center justify-center" title={title}>{children}</span>
  </Marker>;
}

/** Map 공용 마커 배지. `createMarkerElement`가 만든 요소를 그대로 붙인다. */
export function MarkerBadge({ markerIcon, markerColor, incident, selected = false }: { markerIcon: string; markerColor: string | null; incident: boolean; selected?: boolean }) {
  const hostRef = useRef<HTMLSpanElement | null>(null);
  useLayoutEffect(() => {
    const host = hostRef.current;
    if (host === null) return;
    const size = incident ? MAP_MARKERS.transportSize : MAP_MARKERS.placeSize;
    const element = createMarkerElement({ markerIcon, markerColor, size });
    // 원본 팩토리의 글리프는 텍스트이므로 지름과 별도로 크기를 맞춘다.
    element.style.fontSize = `${incident ? MAP_MARKERS.transportIconSize : MAP_MARKERS.placeIconSize}px`;
    // 접근 이름은 바깥 마커 버튼이 갖는다. 배지는 장식이다.
    element.removeAttribute("role");
    element.setAttribute("aria-hidden", "true");
    element.dataset.markerIcon = markerIcon;
    if (selected) { element.style.outline = SELECTED_OUTLINE; element.style.outlineOffset = "2px"; }
    host.replaceChildren(element);
    return () => element.remove();
  }, [markerIcon, markerColor, incident, selected]);
  return <span ref={hostRef} className="contents" />;
}

/** 묶음은 원 안에서만 축약하고, 접근 이름과 실제 건수는 생략하지 않는다. */
export function ClusterBubble({ count, unit }: { count: number; unit: string }) {
  const text = clusterBubbleText(count, unit);
  const style: CSSProperties = {
    width: MAP_MARKERS.clusterSize, height: MAP_MARKERS.clusterSize, fontSize: clusterBubbleFontSize(text),
  };
  return <span data-feature-count={count} className="flex items-center justify-center rounded-full bg-brand leading-none font-bold tracking-tight whitespace-nowrap text-brand-foreground shadow-elevated ring-2 ring-card select-none"
    style={style} aria-hidden="true">{text}</span>;
}

/**
 * Map 겹친 지점 팝업과 같은 옵션(닫기 버튼, 지도 클릭으로 닫지 않음)의 라이브러리 `Popup`.
 * Escape는 팝업 안 어디에 포커스가 있든(목록 버튼·닫기 버튼) 팝업을 닫는다.
 */
export function OverlapPopup({ lngLat, onClose, children }: { lngLat: [number, number]; onClose: () => void; children: ReactNode }) {
  const contentRef = useRef<HTMLDivElement | null>(null);
  const onCloseRef = useRef(onClose);
  useLayoutEffect(() => { onCloseRef.current = onClose; });
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      const popup = contentRef.current?.closest(".maplibregl-popup");
      if (!popup || !(event.target instanceof Node) || !popup.contains(event.target)) return;
      event.preventDefault();
      event.stopPropagation();
      onCloseRef.current();
    };
    document.addEventListener("keydown", handleKeyDown, true);
    return () => document.removeEventListener("keydown", handleKeyDown, true);
  }, []);
  return <Popup lngLat={lngLat} closeButton closeOnClick={false} maxWidth="260px" className="map-overlap-popup [&_.maplibregl-popup-content]:bg-card [&_.maplibregl-popup-content]:text-text-primary" onClose={onClose}>
    <div ref={contentRef}>{children}</div>
  </Popup>;
}

/**
 * 카메라 이동 요청. `id`가 요청의 정체다 — 같은 위치·확대라도 id가 바뀌면 다시 이동한다(손으로 옮긴 뒤
 * 같은 묶음·장소를 다시 누른 경우). 같은 id의 재렌더는 사용자가 옮긴 화면을 되돌리지 않는다.
 */
export type CameraTarget = {
  center: [number, number]; zoom?: number; id: string | number;
  /** 있으면 center와 직전 위치를 함께 담는다. 직전 위치는 화면 안의 현위치(user), 없으면 옮기기 전 지도 중심이다. */
  withPrevious?: { user?: [number, number] };
};

/** 직전 위치와 목표가 요약 패널 아래에 함께 보이는 카메라. 지금보다 확대하지는 않는다. */
function cameraWithPrevious(map: maplibregl.Map, target: [number, number], user?: [number, number]) {
  const previous = user && map.getBounds().contains(user) ? user : map.getCenter();
  // 요약 패널은 통계가 도착하면 다섯 유종까지 커진다(최대 지도 절반 − 40px, globals.css data-station-centered). 지금 높이가 아닌 그 최대를 비운다.
  const top = Math.min(map.getContainer().clientHeight / 2 + 8, 360);
  return map.cameraForBounds(new maplibregl.LngLatBounds(target, target).extend(previous),
    { padding: { top, bottom: 64, left: 56, right: 56 }, maxZoom: map.getZoom(), bearing: map.getBearing() });
}

/** 지도가 준비된 뒤 첫 요청은 바로 옮기고(초기 카메라), 그 뒤 요청은 부드럽게 옮긴다. */
export function CameraRequest({ target }: { target: CameraTarget | undefined }) {
  const map = useMap();
  const appliedRef = useRef<string | number | undefined>(undefined);
  const firstRef = useRef(true);
  const lng = target?.center[0];
  const lat = target?.center[1];
  const zoom = target?.zoom;
  const id = target?.id;
  const withPrevious = target?.withPrevious;
  useEffect(() => {
    if (map === null) return;
    const first = firstRef.current;
    firstRef.current = false;
    if (lng === undefined || lat === undefined || id === undefined || appliedRef.current === id) return;
    appliedRef.current = id;
    const camera = { center: [lng, lat] as [number, number], zoom: zoom === undefined ? map.getZoom() : Math.min(zoom, map.getMaxZoom()) };
    if (first) map.jumpTo(camera);
    else map.easeTo((withPrevious && cameraWithPrevious(map, camera.center, withPrevious.user)) || camera);
  }, [map, lng, lat, zoom, id, withPrevious]);
  return null;
}

export type BoundsTarget = { bounds: [number, number, number, number]; id: string | number };

/** 공개 유가 "지역 이동": [서, 남, 동, 북] 범위를 화면에 맞춘다(한 점뿐인 범위도 너무 확대하지 않게 상한 14). */
export function FitBoundsRequest({ target }: { target: BoundsTarget | undefined }) {
  const map = useMap();
  const appliedRef = useRef<string | number | undefined>(undefined);
  useEffect(() => {
    if (map === null || target === undefined || appliedRef.current === target.id) return;
    appliedRef.current = target.id;
    const [west, south, east, north] = target.bounds;
    const pad = .01;
    map.fitBounds([[west - pad, south - pad], [east + pad, north + pad]], { padding: 32, maxZoom: Math.min(14, map.getMaxZoom()) });
  }, [map, target]);
  return null;
}

/** 내 위치 점. 상호작용 없는 MapLibre 마커라 지도 끌기·확대를 막지 않는다. */
export function UserLocationMarker({ position }: { position: [number, number] | undefined }) {
  const map = useMap();
  const markerRef = useRef<maplibregl.Marker | null>(null);
  const lng = position?.[0];
  const lat = position?.[1];
  useEffect(() => {
    if (map === null) return;
    if (lng === undefined || lat === undefined) { markerRef.current?.remove(); markerRef.current = null; return; }
    if (!markerRef.current) {
      const element = document.createElement("div");
      element.className = "user-location-marker";
      element.setAttribute("role", "img");
      element.setAttribute("aria-label", "내 위치");
      // 주유소 마커(선택 4·묶음 3)보다 위에 그려 주유소 위에 서 있어도 가려지지 않게 한다.
      element.style.zIndex = "6";
      markerRef.current = new maplibregl.Marker({ element }).setLngLat([lng, lat]).addTo(map);
    } else {
      markerRef.current.setLngLat([lng, lat]);
    }
  }, [map, lng, lat]);
  useEffect(() => () => { markerRef.current?.remove(); markerRef.current = null; }, [map]);
  return null;
}

/** 나침반 없는 확대·축소 버튼. 공개 유가 지도는 오른쪽 아래에 배치한다. */
export function ZoomButtons({ position = "top-right" }: { position?: maplibregl.ControlPosition }) {
  const map = useMap();
  useEffect(() => {
    if (map === null) return;
    const control = new maplibregl.NavigationControl({ showCompass: false });
    map.addControl(control, position);
    // e2e 훅(Map과 같다): 컨테이너 DOM에 지도 인스턴스를 매달아 Playwright가 카메라·bounds를 단언할 수 있게 한다.
    const container = map.getContainer() as HTMLElement & { _maplibreMap?: maplibregl.Map };
    container._maplibreMap = map;
    return () => {
      delete container._maplibreMap;
      try { map.removeControl(control); } catch { /* 지도가 이미 지워졌다 */ }
    };
  }, [map, position]);
  return null;
}

/** 지도 출처를 ⓘ 하나로 접은 채 시작한다. MapLibre는 좁은 표시를 처음 한 번 펼치고, 접은 뒤에는 누를 때만 다시 펼친다. */
export function CollapsedAttribution() {
  const map = useMap();
  useEffect(() => {
    map?.getContainer().querySelector(".maplibregl-ctrl-attrib.maplibregl-compact-show")?.classList.remove("maplibregl-compact-show");
  }, [map]);
  return null;
}

/** 배경지도 알림 끝의 목록 보기 안내. 목록 보기가 없는 화면(공개 유가 지도)은 이 꼬리를 떼고 보인다. */
export const MAP_LIST_HINT = " · 목록 보기";

/** 초기화 불가(키 없음·WebGL 없음)는 기본 fallback으로 보이거나 소비자 오류 영역으로 전달한다. 로그는 키를 가린다. */
export function MapUnavailable({ info, onMessage }: { info: VWorldMapFallbackInfo; onMessage?: (message: string | null) => void }) {
  const message = info.reason === "missing-api-key"
    ? `지도 키 없음${MAP_LIST_HINT}`
    : `지도 표시 불가${MAP_LIST_HINT}`;
  useEffect(() => {
    if (info.error) console.warn("[TransportMap] 지도를 초기화하지 못했습니다", redactVWorldText(info.error.message));
  }, [info.error]);
  useEffect(() => {
    onMessage?.(message);
    return () => onMessage?.(null);
  }, [message, onMessage]);
  return onMessage ? null : <div className="absolute inset-0 flex items-center justify-center bg-surface-subtle p-6"><p className="max-w-prose text-center text-sm text-text-secondary">{message}</p></div>;
}

// 타일 정체는 `z/y/x`다. 요청 URL(`vworld://…?fallback=…`)·실패 URL(`https://…`)·MapLibre 타일 좌표에서 같은 값을 만든다.
const WMTS_TILE = /\/req\/wmts\/1\.0\.0\/[^/?#]+\/[^/?#]+\/(\d+)\/(\d+)\/(\d+)\.\w+/;
function tileKeyOf(url: string | undefined): string | undefined {
  const match = url ? WMTS_TILE.exec(url) : null;
  return match ? `${match[1]}/${match[2]}/${match[3]}` : undefined;
}

/**
 * VWorld 배경지도 상태. 라이브러리 `transformRequest`로 요청한 타일을, `onError`(타일 protocol이 대체
 * 이미지로 메운 실패도 여기로 온다)로 실패한 타일을 센다. `onIdle`마다 그 사이 요청한 타일이 모두 실패했으면
 * 배경지도를 불러오지 못한 것으로, 하나라도 성공했으면 회복한 것으로 본다. 타일 하나의 실패(서비스 영역
 * 밖·일시 오류)로는 화면 안내를 띄우지 않는다.
 */
export function useVWorldBasemapHealth() {
  const [basemapFailed, setBasemapFailed] = useState(false);
  const requestedRef = useRef(new Set<string>());
  const failedRef = useRef(new Map<string, string>());
  const transformRequest = useCallback<RequestTransformFunction>((url) => {
    const tile = tileKeyOf(url);
    if (tile) requestedRef.current.add(tile);
    return { url };
  }, []);
  const onError = useCallback((event: MapErrorEvent) => {
    const error = event.error as { message?: string; url?: string } | undefined;
    // 라이브러리 protocol은 HTTP 오류·제공 영역 밖 XML·예상 밖 XML을 대체 이미지로 메우고 URL을 실어 알린다.
    // 200이지만 이미지가 아닌 본문(예: text/html)은 protocol을 통과해 MapLibre 디코드에서 실패하고 URL 없이
    // `sourceId`·`tile`만 실려 온다. 그 타일 좌표로 같은 실패로 센다.
    const canonical = (event as { tile?: { tileID?: { canonical?: { z: number; x: number; y: number } } } }).tile?.tileID?.canonical;
    const tile = tileKeyOf(error?.url) ?? (canonical ? `${canonical.z}/${canonical.y}/${canonical.x}` : undefined);
    if (tile && isVWorldTileError(event)) {
      // 타일마다 남기지 않고 idle에 한 줄로 요약한다. URL은 키를 가린 것만 갖고 있는다.
      failedRef.current.set(tile, redactVWorldUrl(error?.url) ?? `${(event as { sourceId?: string }).sourceId ?? "vworld"} ${tile}: ${redactVWorldText(error?.message) ?? ""}`);
      return;
    }
    console.warn("[TransportMap]", redactVWorldText(error?.message) ?? "unknown map error", redactVWorldUrl(error?.url) ?? "");
  }, []);
  const onIdle = useCallback(() => {
    const requested = requestedRef.current.size;
    const failures = [...failedRef.current].filter(([tile]) => requestedRef.current.has(tile));
    requestedRef.current = new Set();
    failedRef.current = new Map();
    if (requested === 0) return;
    if (failures.length) console.warn(`[TransportMap] VWorld 타일 ${failures.length}/${requested}개를 불러오지 못했습니다(대체 이미지로 표시)`, failures[0][1]);
    setBasemapFailed(failures.length >= requested);
  }, []);
  return { basemapFailed, transformRequest, onError, onIdle };
}
