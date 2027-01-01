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
// - 겹친 지점 팝업 Escape: 공용 선택 목록이 라이브러리 닫기 버튼까지 처리한다.
// - 바탕지도 장애 감지와 복구는 SDK와 Common이 담당한다.

import * as maplibregl from "maplibre-gl";
import {
  Marker, Popup, useMap,
} from "vworld-map-web";
import { useEffect, useEffectEvent, useLayoutEffect, useRef, type ReactNode } from "react";
import { markerColors } from "@/lib/place-marker-style";
import { createMarkerElement } from "@/lib/vendor/map-marker-react";
import { MapClusterBubble } from "@kor-travel/ui/map-presentation";
import { MAP_MARKERS } from "@kor-travel/ui/map-markers";
import { coveredBelow, FUEL_PANEL, listCover, movedByHand, SIDE_INSET } from "@/lib/side-detail";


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
    const { hex, labelColor } = markerColors(markerColor);
    const element = createMarkerElement({ markerIcon, markerColor: hex, size });
    // 원본 팩토리는 글자를 늘 흰색으로 둔다. 공용 색표가 정한 글자색을 쓴다.
    element.style.color = labelColor;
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
  return <MapClusterBubble decorative count={count} unit={unit} />;
}

/**
 * Map 겹친 지점 팝업과 같은 옵션(닫기 버튼, 지도 클릭으로 닫지 않음)의 라이브러리 `Popup`.
 * Escape는 팝업 안 어디에 포커스가 있든(목록 버튼·닫기 버튼) 팝업을 닫는다.
 */
export function OverlapPopup({ lngLat, onClose, children }: { lngLat: [number, number]; onClose: () => void; children: ReactNode }) {
  return <Popup lngLat={lngLat} closeButton closeOnClick={false} maxWidth="260px" className="map-overlap-popup [&_.maplibregl-popup-content]:bg-card [&_.maplibregl-popup-content]:text-text-primary" onClose={onClose}>
    {children}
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
  /** 이용자가 볼 곳을 바꾼 이동(내 위치, 묶음 확대). 지도를 직접 움직인 것과 같이 다룬다. */
  byHand?: boolean;
};

/** 여백을 바꾸면서 옮겨 가는 중인 지도의 가운데. 상세를 닫으며 옮길 때 닫기 전에 보던 가운데를 직전 위치로 쓴다. */
const heading = new WeakMap<maplibregl.Map, maplibregl.LngLatLike>();

/** 직전 위치와 목표가 지도 위의 조작 아래에 함께 보이는 카메라. 지금보다 확대하지는 않는다. */
function cameraWithPrevious(map: maplibregl.Map, target: [number, number], user?: [number, number]) {
  const previous = user && map.getBounds().contains(user) ? user : heading.get(map) ?? map.getCenter();
  // 휴대폰은 지역 칸과 칩이 지도 위 약 110px를 가린다. 왼쪽 칸이 있는 화면은 지도 위가 비어 있다.
  // 아래에는 축척과 출처가 있다. 높은 화면은 칩 아래의 "이전 위치로" 단추 자리도 비운다.
  const [top, bottom] = window.matchMedia(FUEL_PANEL).matches ? [64, 64] : [map.getContainer().clientHeight < 480 ? 124 : 176, 104];
  return map.cameraForBounds(new maplibregl.LngLatBounds(target, target).extend(previous),
    { padding: { top, bottom, left: 56, right: 56 }, maxZoom: map.getZoom(), bearing: map.getBearing() });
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
  const byHand = target?.byHand;
  useEffect(() => {
    if (map === null) return;
    const first = firstRef.current;
    firstRef.current = false;
    if (lng === undefined || lat === undefined || id === undefined || appliedRef.current === id) return;
    appliedRef.current = id;
    const camera = { center: [lng, lat] as [number, number], zoom: zoom === undefined ? map.getZoom() : Math.min(zoom, map.getMaxZoom()) };
    if (first) map.jumpTo(camera);
    else map.easeTo((withPrevious && cameraWithPrevious(map, camera.center, withPrevious.user)) || camera, { byHand });
  }, [map, lng, lat, zoom, id, withPrevious, byHand]);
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
    map.fitBounds([[west - pad, south - pad], [east + pad, north + pad]], { padding: 32, maxZoom: Math.min(14, map.getMaxZoom()) }, { byHand: true });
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
    if (position === "bottom-right") for (const [name, label] of [["in", "확대"], ["out", "축소"]]) {
      const button = map.getContainer().querySelector<HTMLElement>(`.maplibregl-ctrl-zoom-${name}`);
      if (button) { button.title = label; button.setAttribute("aria-label", label); }
    }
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

const SIDE_CARD = ".kt-map-shell-detail, .public-fuel-detail-layer > .kt-map-detail";

/** 목록 옆의 상세 카드에 가린 표식에 키보드 초점이 가거나 겹친 곳을 고르는 창이 가리면, 카드 밖으로 지도를 옮긴다. */
export function useUncover(map: maplibregl.Map | null, side: boolean) {
  useEffect(() => {
    if (!map || !side) return;
    const container = map.getContainer();
    const reveal = ({ target }: FocusEvent) => {
      if (!(target instanceof HTMLElement)) return;
      const shown = target.closest(".maplibregl-popup") ?? (target.matches(".maplibregl-marker:focus-visible") ? target : null);
      const card = document.querySelector(SIDE_CARD)?.getBoundingClientRect();
      if (!shown || !card) return;
      const box = shown.getBoundingClientRect();
      if (box.left < card.right + 8 && box.right > card.left && box.top < card.bottom && box.bottom > card.top) {
        map.panBy([box.left - card.right - 16, 0], { animate: false });
      }
    };
    container.addEventListener("focusin", reveal);
    return () => container.removeEventListener("focusin", reveal);
  }, [map, side]);
}

type Inset = { top: number; right: number; bottom: number; left: number };
const FREE: Inset = { top: 0, right: 0, bottom: 0, left: 0 };

/** 상세와 그 뒤의 목록 가운데 더 높은 시트가 지도를 가린 높이. 큰 글자에서는 상세가 목록보다 낮을 수 있다. */
const sheetCover = (container: HTMLElement) => Math.max(...[SIDE_CARD, ".fuel-station-panel"].map(sheet => coveredBelow(container, document.querySelector(sheet))));

/** 상세 카드, 상세 시트, 목록 시트가 가린 지도의 가장자리. 상세 시트가 열리면 위쪽 단추가 가린 곳도 뺀다. */
function insetOf(container: HTMLElement, open: boolean, side: boolean): Inset {
  if (open && side) return { ...FREE, left: SIDE_INSET };
  const sheet = open ? sheetCover(container) : 0;
  if (!sheet) return { ...FREE, bottom: listCover(container) };
  const box = container.getBoundingClientRect(), bar = document.querySelector(".public-fuel-top")?.getBoundingClientRect();
  // 시트 바로 위의 한 줄은 출처의 자리다. 낮은 화면에서도 그 위에 표식과 가격표의 자리 40px을 남긴다.
  const bottom = sheet + 32;
  return { ...FREE, bottom, top: Math.max(0, Math.min((bar?.bottom ?? box.top) - box.top, box.height - bottom - 40)) };
}

/** 목록과 상세 시트가 지도를 가린 높이, 위쪽 단추의 높이를 CSS에 알린다. 출처와 축척, 시트의 최대 높이가 쓴다. */
function measure(container: HTMLElement, sheet: boolean) {
  const style = container.closest<HTMLElement>(".public-fuel-surface")?.style;
  if (!style) return;
  style.setProperty("--fuel-list-height", `${listCover(container)}px`);
  style.setProperty("--fuel-top-height", `${document.querySelector(".public-fuel-top")?.getBoundingClientRect().height ?? 0}px`);
  const covered = sheet ? sheetCover(container) : 0;
  if (covered) style.setProperty("--fuel-detail-cover", `${covered}px`);
  else style.removeProperty("--fuel-detail-cover");
}

/** 여백을 `next`로 바꾸고 `at`을 옮긴 뒤의 자리가 보이는 부분을 벗어나는지. 가격표는 표식의 오른쪽으로 뻗는다. */
function outOfSight(map: maplibregl.Map, at: [number, number], next: Inset, [dx, dy]: [number, number]) {
  const { clientWidth: width, clientHeight: height } = map.getContainer(), now = map.project(at);
  const x = now.x + dx, y = now.y + dy;
  if (next.left) return x < next.left + 48 || (now.x <= width && x > width - 100);
  // 시트 위의 왼쪽에는 축척이 있다.
  if (next.top && x < 150 && y > height - next.bottom - 52) return true;
  return x < 40 || x > width - 100 || y < next.top + 28 || y > height - next.bottom - 28;
}

/**
 * 상세와 목록이 지도를 가린 만큼 여백을 둔다. 지도 중심과 그 뒤의 이동·범위 맞춤이 보이는 부분을 쓴다.
 * 여백은 보이는 화면을 그대로 둔 채 한 번에 바꾸고 이동만 부드럽게 한다. 뒤이은 이동(표식 고르기, 위치 이동,
 * 내 위치)이 앞의 이동을 끊어도 여백이 중간값에 멈추지 않는다. 고른 장소가 가려지면 그 장소를 가운데로 옮긴다.
 * 상세를 연 채 지도를 직접 움직인 뒤에는 시트의 높이가 바뀌어도 여백만 고치고 보이는 지도는 그대로 둔다.
 */
export function SideInset({ place, side, onSettle }: { place: [number, number] | undefined; side: boolean; onSettle?: (open: boolean) => void }) {
  const map = useMap();
  const open = place !== undefined;
  const placed = useRef(false), steered = useRef(false);
  const at = place?.join();
  useEffect(() => {
    steered.current = false;
    if (map === null || at === undefined) return;
    const steer = (event: object) => { if (movedByHand(event) && !("reopened" in event)) steered.current = true; };
    // 휠 확대는 movestart에 손짓을 담지 않는다. moveend로 보면 고르기 전에 굴린 휠까지 센다.
    map.on("movestart", steer); map.on("wheel", steer);
    return () => { map.off("movestart", steer); map.off("wheel", steer); };
  }, [map, at]);
  useUncover(map, open && side);
  const fit = useEffectEvent((of: maplibregl.Map) => {
    const container = of.getContainer();
    measure(container, open && !side);
    const now = { ...FREE, ...of.getPadding() }, next = insetOf(container, open, side);
    const first = !placed.current;
    placed.current = true;
    if ((Object.keys(next) as (keyof Inset)[]).every(edge => Math.abs(next[edge] - now[edge]) < 1)) return;
    const center = of.getCenter(), point = of.project(center);
    const move: [number, number] = [(next.left - next.right - now.left + now.right) / 2, (next.top - next.bottom - now.top + now.bottom) / 2];
    const target = place && !steered.current && outOfSight(of, place, next, move) ? place : center;
    of.jumpTo({ center: first ? target : of.unproject([point.x + move[0], point.y + move[1]]), padding: next });
    if (first || steered.current) return;
    heading.set(of, target);
    void of.once("moveend", () => heading.delete(of));
    of.easeTo({ center: target });
  });
  const settled = useEffectEvent(() => onSettle?.(open));
  useEffect(() => {
    if (map === null) return;
    fit(map);
    settled();
    // 시트의 높이는 가격 비교를 받거나 목록을 접으면 바뀐다. 이동 중이면 끝난 뒤에 맞춘다.
    let waiting = false;
    const settle = () => { waiting = false; fit(map); };
    const observer = new ResizeObserver(() => {
      if (!map.isMoving()) fit(map);
      else if (!waiting) { waiting = true; void map.once("moveend", settle); }
    });
    for (const sheet of document.querySelectorAll(`${SIDE_CARD}, .fuel-station-panel, .public-fuel-top`)) observer.observe(sheet);
    observer.observe(map.getContainer());
    return () => { observer.disconnect(); map.off("moveend", settle); };
  }, [map, open, side]);
  return null;
}
