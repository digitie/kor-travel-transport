"use client";

import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { ChartLine, LocateFixed } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { CameraRequest, FitBoundsRequest, UserLocationMarker, type BoundsTarget, type CameraTarget } from "@/components/map-overlays";
import { FuelRegionPicker, type FuelAreaChoice, type FuelSelectedRegion } from "@/components/public-fuel-controls";
import { NearbyFuelSearch } from "@/components/nearby-fuel-search";
import { TransportMap } from "@/components/transport-map";
import { Button } from "@/components/ui/button";
import { buttonVariants } from "@/components/ui/button-variants";
import { FUEL_CHART_ORDER } from "@/lib/fuel-chart-model";
import { FROM_MAP_PARAM, MAP_PRODUCT_PARAM, mapProductFromSearch } from "@/lib/public-fuel-statistics";
import { publicFuelGet } from "@/lib/public-fuel";
import {
  LOCATE_MESSAGES, LOCATE_WATCHDOG_MS, RETRYABLE_LOCATE_FAILURES, isLocateFailure, requestUserPosition, type LocateFailure,
} from "@/lib/locate-user";
import { FUEL_PRODUCT_LABELS } from "@/lib/transport-presentation";
import { parsePublicFuelFilters, publicFuelFilterQuery, type PublicFuelFilters } from "@/lib/public-fuel-filters";

// Keep the shared map's existing paths and request cancellation; only its reader changes.
const loadFuel: typeof publicFuelGet = (path, signal) => publicFuelGet(path.replace(/^transport\//, ""), signal);

const PRODUCT_STORAGE_KEY = "transport.public-fuel.products";
const PRODUCT_STORAGE_EVENT = "transport:public-fuel-products";
const FILTER_STORAGE_KEY = "transport.public-fuel.filters";
const FILTER_STORAGE_EVENT = "transport:public-fuel-filters";

function subscribeToFilterPreferences(callback: () => void) {
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === FILTER_STORAGE_KEY) callback();
  };
  window.addEventListener("storage", onStorage);
  window.addEventListener(FILTER_STORAGE_EVENT, callback);
  return () => {
    window.removeEventListener("storage", onStorage);
    window.removeEventListener(FILTER_STORAGE_EVENT, callback);
  };
}

function getStoredFilters() {
  try { return window.localStorage.getItem(FILTER_STORAGE_KEY); }
  catch { return null; }
}

function subscribeToProductPreferences(callback: () => void) {
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === PRODUCT_STORAGE_KEY) callback();
  };
  window.addEventListener("storage", onStorage);
  window.addEventListener(PRODUCT_STORAGE_EVENT, callback);
  return () => {
    window.removeEventListener("storage", onStorage);
    window.removeEventListener(PRODUCT_STORAGE_EVENT, callback);
  };
}

function getStoredProducts() {
  try { return window.localStorage.getItem(PRODUCT_STORAGE_KEY); }
  catch { return null; }
}

function canWriteStorage() {
  if (typeof window === "undefined") return true;
  try {
    const probe = `${PRODUCT_STORAGE_KEY}.probe`;
    window.localStorage.setItem(probe, "1");
    window.localStorage.removeItem(probe);
    return true;
  } catch { return false; }
}

function parseProductPreferences(value: string | null): string[] {
  if (value === null) return [];
  try {
    const parsed: unknown = JSON.parse(value);
    if (Array.isArray(parsed)) {
      return [...new Set(parsed.filter((code): code is string =>
        typeof code === "string" && Object.hasOwn(FUEL_PRODUCT_LABELS, code)))];
    }
  } catch { /* 잘못 저장된 값은 전체 유종으로 복원한다. */ }
  return [];
}

/** `from=map`: 통계 화면의 "유가 지도"가 새 지도를 쌓지 않고 뒤로 가게 한다(화면이 첫 렌더에 읽고 주소에서 지운다). */
function statisticsHref(products: string[]) {
  const product = FUEL_CHART_ORDER.find(code => products.includes(code));
  return `/statistics?${new URLSearchParams({ ...(product && product !== "B027" ? { product } : {}), [FROM_MAP_PARAM]: "map" })}`;
}

export function PublicFuelMap({ refreshEnabled = false }: { refreshEnabled?: boolean }) {
  const [nearby, setNearby] = useState(false);
  const nearbyTrigger = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    function restoreNearby(event: PopStateEvent) {
      setNearby(Boolean(event.state?.fuelNearby));
      if (nearby && !event.state?.fuelNearby) requestAnimationFrame(() => nearbyTrigger.current?.focus());
    }
    window.addEventListener("popstate", restoreNearby);
    return () => window.removeEventListener("popstate", restoreNearby);
  }, [nearby]);
  function openNearby() {
    window.history.pushState({ fuelNearby: true }, "");
    setNearby(true);
  }
  function closeNearby() {
    if (window.history.state?.fuelNearby) window.history.back();
    else {
      setNearby(false);
      requestAnimationFrame(() => nearbyTrigger.current?.focus());
    }
  }
  const [location, setLocation] = useState<CameraTarget>();
  const [locating, setLocating] = useState(false);
  const [locationError, setLocationError] = useState<LocateFailure>();
  // 한 번 위치를 찾은 뒤에는 위치가 바뀌는 대로 점만 옮긴다(카메라는 다시 옮기지 않는다).
  const [userPosition, setUserPosition] = useState<[number, number]>();
  const watch = useRef<number | undefined>(undefined);
  const [temporaryProducts, setTemporaryProducts] = useState<string[]>();
  const storedProducts = useSyncExternalStore(subscribeToProductPreferences, getStoredProducts, () => null);
  // 주소의 유종(`?product=`, 통계 화면의 지도 링크)은 이 화면을 그 유종 하나로 연다. 저장한 선택은 덮어쓰지 않고, 사용자가 지도에서
  // 유종을 고르면 그 선택을 저장하고 주소에서 지운다(뒤로 가기·새로고침이 옛 유종으로 되돌리지 않게). 서버 렌더도 같은 주소를 읽는다.
  const urlProduct = mapProductFromSearch(useSearchParams());
  const [dismissedUrlProduct, setDismissedUrlProduct] = useState<string | null>(null);
  const linkedProduct = urlProduct && urlProduct !== dismissedUrlProduct ? urlProduct : null;
  // 링크 유종 안내가 "바꾸면 저장합니다"라고 말해도 되는지(저장이 막힌 브라우저면 이번 화면에서만 바뀐다). 안내는 팝오버를 연 뒤에만 그린다.
  const [storageWritable] = useState(canWriteStorage);
  const products = useMemo(() => temporaryProducts ?? (linkedProduct ? [linkedProduct] : parseProductPreferences(storedProducts)),
    [temporaryProducts, linkedProduct, storedProducts]);
  // 필터는 이 브라우저에 저장한다(저장이 막히면 이번 화면에서만 유지). 서버가 적용한다.
  const [temporaryFilters, setTemporaryFilters] = useState<PublicFuelFilters>();
  const storedFilters = useSyncExternalStore(subscribeToFilterPreferences, getStoredFilters, () => null);
  const filters = useMemo(() => temporaryFilters ?? parsePublicFuelFilters(storedFilters), [temporaryFilters, storedFilters]);
  const filterQuery = publicFuelFilterQuery(filters, products);
  const [regionCurrent, setRegionCurrent] = useState<FuelAreaChoice>();
  // 연 순간의 지도 중심. 지역 칩이 없을 때(places 실패·대기) 대화상자가 그 중심의 시군구를 미리 고른다.
  const [regionCenter, setRegionCenter] = useState<[number, number]>();
  // 지역 이동에서 고른 시군구. 범위 요약의 지역 칩은 이것 하나만 보인다(새로고침하면 다시 화면 대표 시군구).
  const [selectedRegion, setSelectedRegion] = useState<FuelSelectedRegion>();
  const [regionOpen, setRegionOpen] = useState(false);
  const [regionTarget, setRegionTarget] = useState<BoundsTarget>();
  // 지역 버튼은 요약 안에 있어 대화상자 트리거가 아니다. 연 버튼을 기억해 닫을 때 초점을 돌려준다.
  const opener = useRef<HTMLElement | null>(null);
  const rememberOpener = (element?: HTMLElement | null) => {
    opener.current = element ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null);
  };
  const request = useRef(0);
  // 진행 중인 요청이 있으면 새 요청을 겹쳐 보내지 않는다(연타·키보드 반복).
  const inFlight = useRef(false);
  const timeout = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => {
    request.current++;
    clearTimeout(timeout.current);
    if (watch.current !== undefined) navigator.geolocation?.clearWatch(watch.current);
    watch.current = undefined;
  }, []);
  function onFiltersChange(value: PublicFuelFilters) {
    try {
      window.localStorage.setItem(FILTER_STORAGE_KEY, JSON.stringify(value));
      setTemporaryFilters(undefined);
      window.dispatchEvent(new Event(FILTER_STORAGE_EVENT));
    } catch {
      setTemporaryFilters(value);
    }
  }
  // 링크 유종을 버린다(주소의 product만 지우고 좌표는 남긴다). Next가 replaceState를 라우터 상태와 맞춘다.
  function dropLinkedProduct() {
    if (!linkedProduct) return;
    setDismissedUrlProduct(linkedProduct);
    try {
      const next = new URL(window.location.href);
      next.searchParams.delete(MAP_PRODUCT_PARAM);
      window.history.replaceState(null, "", `${next.pathname}${next.search}${next.hash}`);
    } catch { /* 주소를 바꿀 수 없어도 이 화면의 선택은 위 상태로 따른다. */ }
  }
  function onProductsChange(value: string[]) {
    dropLinkedProduct();
    try {
      window.localStorage.setItem(PRODUCT_STORAGE_KEY, JSON.stringify(value));
      setTemporaryProducts(undefined);
      window.dispatchEvent(new Event(PRODUCT_STORAGE_EVENT));
    } catch {
      setTemporaryProducts(value);
    }
  }

  const inKorea = (longitude: number, latitude: number) => Number.isFinite(longitude) && Number.isFinite(latitude)
    && longitude >= 124 && longitude <= 132 && latitude >= 32 && latitude <= 39.5;
  // 추적을 멈추면 점도 지운다. 오래된 위치를 현재 위치처럼 남기지 않는다.
  function stopWatching() {
    if (watch.current !== undefined) navigator.geolocation?.clearWatch(watch.current);
    watch.current = undefined;
  }
  function startWatching(geolocation: Geolocation) {
    if (watch.current !== undefined || typeof geolocation.watchPosition !== "function") return;
    watch.current = geolocation.watchPosition(next => {
      const { longitude: x, latitude: y } = next.coords;
      if (inKorea(x, y)) setUserPosition([x, y]);
    }, error => {
      // 권한 철회만 추적을 끝낸다. 신호 끊김·시간 초과는 일시적이라 마지막 점을 유지하고 계속 기다린다.
      if (error?.code !== 1) return;
      stopWatching();
      setUserPosition(undefined);
    }, { enableHighAccuracy: false, maximumAge: 30_000 });
  }
  function fail(id: number, failure: LocateFailure) {
    if (request.current !== id) return;
    clearTimeout(timeout.current);
    inFlight.current = false;
    setLocating(false);
    setLocationError(failure);
    if (failure === "denied") { stopWatching(); setUserPosition(undefined); }
  }
  function locate() {
    if (inFlight.current) return;
    const id = ++request.current;
    clearTimeout(timeout.current);
    if (window.isSecureContext === false) { setLocationError("insecure"); return; }
    const geolocation = navigator.geolocation;
    if (!geolocation) { setLocationError("unsupported"); return; }
    inFlight.current = true;
    setLocationError(undefined);
    setLocating(true);
    // 안전 상한: 응답 없는 위치 제공자에서 버튼이 계속 돌지 않게 한다. 늦게 온 위치는 그대로 반영한다
    // (권한 창을 오래 본 경우). 사용자가 다시 누르면 새 요청이 이전 응답을 대신한다.
    timeout.current = setTimeout(() => {
      if (request.current !== id || !inFlight.current) return;
      inFlight.current = false;
      setLocating(false);
      setLocationError("timeout");
    }, LOCATE_WATCHDOG_MS);
    requestUserPosition(geolocation).then(position => {
      if (request.current !== id) return;
      const { longitude, latitude } = position.coords;
      if (!inKorea(longitude, latitude)) { fail(id, "outside"); return; }
      clearTimeout(timeout.current);
      inFlight.current = false;
      setLocating(false);
      setLocationError(undefined);
      setLocation({ center: [longitude, latitude], zoom: 14, id: `location:${id}` });
      setUserPosition([longitude, latitude]);
      startWatching(geolocation);
    }, (failure: unknown) => fail(id, isLocateFailure(failure) ? failure : "unavailable"));
  }
  return <main className="public-fuel-surface" aria-label="주변 주유소 유가 지도">
    <div className="absolute inset-0" inert={nearby} style={{ visibility: nearby ? "hidden" : undefined }}>
    <TransportMap mode="fuel" load={loadFuel} mapOnly publicFuel={{
      products, onProductsChange, refreshEnabled, filterQuery, filters, onFiltersChange,
      selectedRegion, onClearRegion: () => setSelectedRegion(undefined),
      linkedProduct: linkedProduct && !temporaryProducts
        ? { code: linkedProduct, saved: storedProducts === null ? null : parseProductPreferences(storedProducts), canSave: storageWritable, onUseSaved: dropLinkedProduct } : undefined,
      onOpenRegion: (current, element, center) => {
        rememberOpener(element); setRegionCurrent(current); setRegionCenter(center); setRegionOpen(true);
      },
    }} layers={<><CameraRequest target={location} /><UserLocationMarker position={userPosition} /><FitBoundsRequest target={regionTarget} /></>} />
    <FuelRegionPicker open={regionOpen} onOpenChange={setRegionOpen} load={loadFuel} current={regionCurrent} center={regionCenter}
      onConfirm={(bounds, region) => {
        setSelectedRegion(region);
        setRegionTarget({ bounds, id: `${region.label}:${Date.now()}` });
      }} onRelease={selectedRegion ? () => setSelectedRegion(undefined) : undefined} returnFocus={opener} />
    <div className="public-fuel-location">
      <div className="public-fuel-location-actions">
        <Button type="button" variant="outline" onClick={locate} loading={locating} aria-label="내 위치 주변 유가 보기">
          <LocateFixed aria-hidden="true" size={18} />
        </Button>
        <Button ref={nearbyTrigger} type="button" variant="outline" aria-pressed={nearby} onClick={openNearby}>주변 최저가</Button>
        {/* 지역별 통계로 가는 공개 화면의 유일한 입구. 고른 유종이 있으면 그 유종으로 연다. */}
        <Link className={buttonVariants({ variant: "outline" })} href={statisticsHref(products)} aria-label="지역별 유가 통계">
          <ChartLine aria-hidden="true" size={18} /><span aria-hidden="true">통계</span>
        </Link>
      </div>
      {locationError ? <div className="public-fuel-location-status" data-failure={locationError}>
        <p role="status">{LOCATE_MESSAGES[locationError]}</p>
        {RETRYABLE_LOCATE_FAILURES.has(locationError)
          ? <Button type="button" variant="outline" size="sm" className="public-fuel-location-retry" onClick={locate}>다시 시도</Button> : null}
      </div> : null}
    </div>
    </div>
    {nearby && <NearbyFuelSearch initialProduct={products.find(code => FUEL_CHART_ORDER.includes(code)) ?? "B027"}
      onClose={closeNearby} />}
  </main>;
}
