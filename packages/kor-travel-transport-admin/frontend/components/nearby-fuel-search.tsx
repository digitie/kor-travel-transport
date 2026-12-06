"use client";

import { useEffect, useRef, useState } from "react";
import { NearbyFuelMap } from "./nearby-fuel-map";
import { StationAddressActions } from "./station-address-actions";
import { Button } from "./ui/button";
import { NativeSelect } from "./ui/native-select";
import { NativeSelectOption } from "./ui/native-select-option";
import { FUEL_CHART_ORDER } from "@/lib/fuel-chart-model";
import { FUEL_PRODUCT_LABELS } from "@/lib/transport-presentation";
import { LOCATE_MESSAGES, LOCATE_WATCHDOG_MS, isLocateFailure, requestUserPosition } from "@/lib/locate-user";
import { loadNearbyFuel, type NearbyStation } from "@/lib/nearby-fuel";

type Position = [number, number];

function distanceLabel(meters: number) {
  return meters < 1000 ? `${Math.round(meters)}m` : `${(meters / 1000).toFixed(1)}km`;
}

function NearbyResults({ origin, product }: { origin: Position; product: string }) {
  const [result, setResult] = useState<Awaited<ReturnType<typeof loadNearbyFuel>>>();
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const list = useRef<HTMLOListElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    loadNearbyFuel(origin, product, controller.signal).then(data => {
      if (!controller.signal.aborted) setResult(data);
    }, err => {
      if (!controller.signal.aborted) setError(err instanceof Error && /[가-힣]/.test(err.message)
        ? err.message : "주유소 가격을 불러오지 못했습니다.");
    });
    return () => controller.abort();
  }, [origin, product]);
  if (!result) return <p className="p-4" role="status">{error || "주변 주유소 가격을 확인하는 중입니다…"}</p>;
  function selectMarker(id: string) {
    setSelected(id);
    list.current?.querySelector<HTMLElement>(`[data-station="${CSS.escape(id)}"]`)?.scrollIntoView({ block: "nearest" });
  }
  return <div className="nearby-fuel-results">
    <NearbyFuelMap origin={origin} stations={result.stations} selectedId={selected} onSelect={selectMarker} />
    <section className="min-h-0 overflow-auto bg-card px-3 pb-4" aria-label="가격순 주유소 목록">
      <h2 className="py-2 font-semibold">가격 낮은 순 · {result.stations.length}곳</h2>
      {result.stale && <p role="status">가격 갱신이 지연되고 있습니다.</p>}
      {result.stations.length === 0 && <p role="status">10km 안에 이 유종의 가격이 등록된 주유소가 없습니다.</p>}
      <ol ref={list} className="divide-y">
        {result.stations.map((station, index) => <li key={station.station_key} data-station={station.station_key}
          className={selected === station.station_key ? "rounded bg-surface-subtle p-2" : "p-2"}>
          <Button variant="ghost" className="h-auto min-h-11 w-full justify-start whitespace-normal text-left"
            aria-pressed={selected === station.station_key} onClick={() => setSelected(station.station_key)}>
            <span className="mr-2 font-bold text-brand">{index + 1}위</span>
            <span className="min-w-0">
              <span className="block font-semibold">{station.name}</span>
              <span className="block text-sm text-text-secondary">직선 {distanceLabel(station.distance_m)}</span>
            </span>
            <span className="ml-2 whitespace-nowrap font-bold">{station.price.toLocaleString("ko-KR")}원/L</span>
          </Button>
          {selected === station.station_key && <StationDestination station={station} />}
        </li>)}
      </ol>
    </section>
  </div>;
}

function StationDestination({ station }: { station: NearbyStation }) {
  return <div className="space-y-2 py-1">
    {station.address && <p>{station.address}</p>}
    <StationAddressActions station={station} />
  </div>;
}

function NearbyPosition({ product }: { product: string }) {
  const [position, setPosition] = useState<Position>();
  const [message, setMessage] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const timeout = setTimeout(() => { if (!controller.signal.aborted) setMessage(LOCATE_MESSAGES.timeout); }, LOCATE_WATCHDOG_MS);
    async function locate() {
      if (window.isSecureContext === false) throw "insecure";
      if (!navigator.geolocation) throw "unsupported";
      const { coords: { longitude, latitude } } = await requestUserPosition(navigator.geolocation, [
        { enableHighAccuracy: true, maximumAge: 0, timeout: 12_000 },
        { enableHighAccuracy: false, maximumAge: 15_000, timeout: 8_000 },
      ], controller.signal);
      if (!(longitude >= 124 && longitude <= 132 && latitude >= 32 && latitude <= 39.5)) throw "outside";
      if (!controller.signal.aborted) setPosition([longitude, latitude]);
    }
    locate().catch(reason => {
      if (!controller.signal.aborted) setMessage(LOCATE_MESSAGES[isLocateFailure(reason) ? reason : "unavailable"]);
    }).finally(() => clearTimeout(timeout));
    return () => { controller.abort(); clearTimeout(timeout); };
  }, []);
  if (!position) return <p role="status" className="p-4">{message || "내 위치를 확인하는 중입니다…"}</p>;
  return <NearbyResults key={product} product={product} origin={position} />;
}

export function NearbyFuelSearch({ initialProduct, onClose }: { initialProduct: string; onClose: () => void }) {
  const [product, setProduct] = useState(initialProduct);
  const [search, setSearch] = useState(0);
  const closeButton = useRef<HTMLButtonElement>(null);
  useEffect(() => { closeButton.current?.focus(); }, []);
  useEffect(() => {
    function escape(event: KeyboardEvent) {
      if (event.key === "Escape" && !event.defaultPrevented) onClose();
    }
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [onClose]);
  return <section className="nearby-fuel-search" aria-label="주변 최저가 찾기">
    <header className="flex flex-wrap items-center justify-between gap-2 border-b p-2">
      <h1 className="font-semibold">내 위치 10km 최저가</h1>
      <Button ref={closeButton} variant="outline" onClick={onClose}>일반 지도로</Button>
      <div className="flex w-full items-center justify-between gap-2">
        <NativeSelect aria-label="비교할 유종" value={product} onChange={event => setProduct(event.target.value)}>
          {FUEL_CHART_ORDER.map(code => <NativeSelectOption key={code} value={code}>{FUEL_PRODUCT_LABELS[code]}</NativeSelectOption>)}
        </NativeSelect>
        <Button variant="outline" onClick={() => setSearch(value => value + 1)}>내 위치로 다시 찾기</Button>
      </div>
    </header>
    <NearbyPosition key={search} product={product} />
  </section>;
}
