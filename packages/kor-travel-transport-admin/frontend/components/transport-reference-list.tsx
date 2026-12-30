"use client";

import { failureNote } from "@/lib/failure-text";
import { ErrorText } from "@kor-travel/ui/request-id-note";
import dynamic from "next/dynamic";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { MapFilterBar, MapFilterField } from "@kor-travel/ui/map-controls";

import { EmptyState } from "@/components/empty-state";
import { FilterBar, FilterField } from "@/components/filter-bar";
import { SectionCard } from "@/components/section-card";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useSeoulToday } from "@/lib/journey-hooks";
import { loadWithTransientRetry, retryNotice, useRetryReady, type RetryNotice } from "@/lib/place-retry";
import { dateTime, hasCoordinates, seoulDate, transportGet, type Place, type StoredFerry } from "@/lib/journey";
import { FerryDepartures, MultiSearch, PlaceDetails } from "./journey-controls";
import { ManualLocationEditor } from "./place-inspector";
import { RailTimetables } from "./rail-timetables";

const TransportMap = dynamic(() => import("./transport-map").then((module) => module.TransportMap), { ssr: false, loading: () => <p className="py-11 text-xs text-text-secondary">지도를 준비하는 중입니다…</p> });
import { effectiveFerryServiceDate, portsNeedingLocation, referenceDescription } from "@/lib/reference-places";

export function TransportReferenceList({ kind, children }: { kind: "rail_station" | "ferry_port"; children?: ReactNode }) {
  const state = useTransportReferenceList({ kind, children });
  const { mapItems, activePlace, view, setView, focusRevision, selectMarker, detailResult, displayName, setActivePlace, effectiveDate, selected, rail, today, setServiceDate, line, setLine, lines, loading, reloadReady, setReload, message, error, filtered, routeQuery, setRouteQuery, comparison, saveLocation } = state;
  return <section className="journey-workbench map-route">
    <div id="ferry-map" className="map-route-primary" tabIndex={-1}><TransportMap places={mapItems} selectedPlace={activePlace} view={view} onViewChange={setView} focusRevision={focusRevision}
      onSelectPlace={selectMarker}
      detailTitle={activePlace ? displayName(activePlace) : undefined}
      onCloseDetails={() => setActivePlace(null)} details={activePlace ? <>
        <PlaceDetails place={activePlace} showHeading={false} onShowMap={() => setView("map")} />
        {!rail ? <PortSchedule place={activePlace} name={displayName(activePlace)} result={detailResult} /> : null}
        {!rail && activePlace.provider_id && (activePlace.location_needed || activePlace.location_source === "admin_manual")
          ? <ManualLocationEditor key={activePlace.id} place={activePlace} onSaved={saveLocation} onReload={() => { setActivePlace(null); setReload((value) => value + 1); }} /> : null}
      </> : undefined}
      filterSummary={`${effectiveDate} · ${selected.length}/5곳 선택`}
      toolbar={<ReferenceFilters rail={rail} today={today} effectiveDate={effectiveDate} setServiceDate={setServiceDate} line={line} setLine={setLine} lines={lines} loading={loading} reloadReady={reloadReady} setReload={setReload} setView={setView} />}
      feedback={<>{message ? <p className="text-xs text-text-secondary" role="status">{message}</p> : null}{error ? <Alert variant="destructive"><AlertDescription><ErrorText>{error}</ErrorText></AlertDescription></Alert> : null}</>}
      listPlaces={false} listCount={Math.min(filtered.length, 60)} listContent={<ReferenceSearch state={state} />} /></div>
      <ReferenceComparisons selected={selected} rail={rail} effectiveDate={effectiveDate} today={today} routeQuery={routeQuery} setRouteQuery={setRouteQuery} comparison={comparison} displayName={displayName} children={children} />
  </section>;
}


function ReferenceSearch({ state }: { state: ReturnType<typeof useTransportReferenceList> }) {
  const { rail, items, needed, neededOnly, setNeededOnly, query, setQuery, filtered, keyOf, displayName, selected, toggle, inspect } = state;
  return <>
    <p className="text-xs text-text-secondary">저장된 {rail ? "역" : "항구"} {items.length.toLocaleString("ko-KR")}곳 · 지도 좌표 {items.filter(hasCoordinates).length}곳</p>
    {needed.length || neededOnly ? <Button type="button" variant="outline" size="sm" className="w-fit" aria-pressed={neededOnly} onClick={() => setNeededOnly(value => !value)}>위치 확인 필요 {needed.length}곳{neededOnly ? " · 전체 보기" : ""}</Button> : null}
    <MultiSearch label={rail ? "역 또는 노선 검색" : "항구 검색"} query={query} onQuery={setQuery}
      options={filtered.map(item => ({ id: keyOf(item), name: displayName(item), description: referenceDescription(item, rail) }))}
      selected={selected.map(item => ({ id: keyOf(item), name: displayName(item) }))}
      onSelect={toggle}
      onInspect={id => {
        const place = items.find(item => keyOf(item) === id);
        if (place) inspect(place);
      }}
      scrollable={false}
    />
    <a className="inline-link" href="#ferry-comparison">선택한 항구 운항편 비교</a>
  </>;
}

// 조회·선택·요청 수명은 이 도메인 훅이, 아래 컴포넌트는 표현을 소유한다.
function useTransportReferenceList({ kind }: { kind: "rail_station" | "ferry_port"; children?: ReactNode }) {
  const [view, setView] = useState<"map" | "list">("map");
  const [items, setItems] = useState<Place[]>([]);
  const [query, setQuery] = useState("");
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [activePlace, setActivePlace] = useState<Place | null>(null);
  const [focusRevision, setFocusRevision] = useState(0);
  const [message, setMessage] = useState("저장된 기준정보를 읽는 중입니다…");
  const [error, setError] = useState("");
  const [selectionError, setSelectionError] = useState("");
  const [reload, setReload] = useState(0);
  // 기준정보 목록 조회 실패의 서버 안내·재조회 허락 시각(장소 지도 입장 제한의 429·504).
  const [catalogNotice, setCatalogNotice] = useState<RetryNotice | null>(null);
  const [serviceDate, setServiceDate] = useState(seoulDate);
  const [routeQuery, setRouteQuery] = useState("");
  const [line, setLine] = useState("");
  const [neededOnly, setNeededOnly] = useState(false);
  const rail = kind === "rail_station";
  const restoredPort = useRef(false);
  const today = useSeoulToday();
  const effectiveDate = effectiveFerryServiceDate(serviceDate, today);
  useEffect(() => {
    const controller = new AbortController();
    // 장소 지도 입장 제한의 일시 혼잡(429)은 한 번 자동으로 다시 묻는다(lib/place-retry.ts).
    loadWithTransientRetry<{ items: Place[] }>(transportGet, `transport/features/places?kind=${kind}&include_unlocated=true&limit=5000`, controller.signal).then((payload) => {
      if (controller.signal.aborted) return;
      setError(""); setCatalogNotice(null); setItems(payload.items); setMessage(payload.items.length ? "" : "아직 저장된 기준정보가 없습니다.");
      if (!rail) {
        const ports = new Map(payload.items.map(place => [place.provider_id, place]));
        setSelectedIds(current => current.filter(id => ports.has(id)));
        setActivePlace(current => current?.provider_id ? ports.get(current.provider_id) ?? null : null);
      }
      const port = new URLSearchParams(window.location.search).get("port");
      if (!rail && !restoredPort.current && port) {
        if (payload.items.some((item) => item.provider_id === port)) setSelectedIds([port]);
        else setSelectionError("링크의 항구 코드를 저장된 항구에서 찾을 수 없습니다. 항구를 다시 검색해 주세요.");
      }
      restoredPort.current = true;
    }).catch((reason: unknown) => {
      if (controller.signal.aborted) return;
      const notice = retryNotice(reason);
      setMessage(""); setCatalogNotice(notice);
      setError(failureNote(notice ? `기준정보를 불러오지 못했습니다. ${notice.message}` : "기준정보를 불러오지 못했습니다. 다시 조회해 주세요.", reason));
    });
    return () => controller.abort();
  }, [kind, rail, reload]);
  // "저장 정보 새로고침"은 기준정보 조회의 Retry-After가 지나기 전에는 누를 수 없다.
  const reloadReady = useRetryReady(catalogNotice?.retryAt);

  const keyOf = (place: Place) => rail ? String(place.id) : place.provider_id ?? String(place.id);
  const selectedKeys = new Set(selectedIds);
  // 역은 목록 순서, 항구는 사용자가 고른 순서를 유지한다.
  const selected = rail ? items.filter(item => selectedKeys.has(keyOf(item)))
    : selectedIds.flatMap(id => items.find(item => item.provider_id === id) ?? []);
  const nameCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const item of items) counts.set(item.name, (counts.get(item.name) ?? 0) + 1);
    return counts;
  }, [items]);
  const displayName = (item: Pick<Place, "name" | "provider_id">) => !rail && (nameCounts.get(item.name) ?? 0) > 1
    ? `${item.name} · ${item.provider_id ?? "코드 미제공"} · 지역 미확인` : item.name;
  // 비교에 포함된 항구는 같은 응답을 쓴다. 목록 상세나 여섯째 마커는 비교를 바꾸지 않는다.
  const activeId = !rail && activePlace?.provider_id;
  const comparison = useStoredFerry(rail ? "" : selectedIds.join(","), effectiveDate, reload);
  const extra = useStoredFerry(activeId && !selectedKeys.has(activeId) ? activeId : "", effectiveDate, reload);
  const detailResult = activeId && selectedKeys.has(activeId) ? comparison : extra;
  const { loading } = comparison;

  const lines = useMemo(() => [...new Set(items.flatMap((item) => item.line_names))].sort(), [items]);
  const needed = useMemo(() => portsNeedingLocation(items), [items]);
  const filtered = useMemo(() => (neededOnly ? needed : items).filter((item) => (!line || item.line_names.includes(line)) && query.trim().split(/\s+/).every((term) => [item.name, item.provider_id, item.subtitle, item.address, ...item.line_names].join(" ").includes(term))), [items, needed, neededOnly, query, line]);
  function selectMarker(place: Place) {
    inspect(place);
    if (!rail && !place.provider_id) return;
    setSelectionError("");
    const id = keyOf(place);
    setSelectedIds(current => current.includes(id) || current.length >= 5 ? current : [...current, id]);
  }
  function toggle(id: string) {
    if (!rail && !items.some(place => place.provider_id === id)) {
      setSelectionError("공식 항구 코드가 없어 시간표를 연결할 수 없습니다.");
      return;
    }
    setSelectionError("");
    setSelectedIds((current) => current.includes(id) ? current.filter((value) => value !== id) : current.length < 5 ? [...current, id] : current);
    if (activePlace && keyOf(activePlace) === id) setActivePlace(null);
  }
  function inspect(place: Place) { setActivePlace(place); setFocusRevision((value) => value + 1); }
  function saveLocation(updated: Place) {
    const saved = { ...updated, location_needed: false };
    setItems((current) => current.map((item) => item.id === saved.id ? saved : item));
    setActivePlace(saved);
  }
  // 비교 선택은 항구 검색 필터가 아니다. 상세나 시간표가 바뀌어도 지도 입력을 유지한다.
  const located = useMemo(() => filtered.filter(hasCoordinates), [filtered]);
  const mapItems = rail && selected.length ? selected.filter(hasCoordinates) : located;

  return { mapItems, activePlace, view, setView, focusRevision, inspect, selectMarker, keyOf, detailResult, displayName, setActivePlace, effectiveDate, selected, rail, today, setServiceDate, line, setLine, lines, loading, reloadReady, setReload, message, error: error || selectionError, filtered, items, query, setQuery, toggle, routeQuery, setRouteQuery, comparison, needed, neededOnly, setNeededOnly, saveLocation };
}


function useStoredFerry(ids: string, date: string, reload: number) {
  const [state, setState] = useState<{ key: string; data?: StoredFerry; error?: string }>();
  const query = new URLSearchParams({ port_ids: ids, date }).toString();
  const key = query + "/" + reload;
  useEffect(() => {
    if (!ids) {
      setState(undefined);
      return;
    }
    const controller = new AbortController();
    transportGet<StoredFerry>("transport/ports/timetables?" + query, controller.signal)
      .then(data => { if (!controller.signal.aborted) setState({ key, data }); })
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) setState({ key, error: failureNote("저장된 운항 정보를 불러오지 못했습니다. 다시 조회해 주세요.", reason) });
      });
    return () => controller.abort();
  }, [ids, key, query]);
  const current = ids && state?.key === key ? state : undefined;
  return { loading: Boolean(ids && !current), stored: current?.data, error: current?.error, date };
}

function PortSchedule({ place, name, result, query }: {
  place: Place; name: string; result: ReturnType<typeof useStoredFerry>; query?: string;
}) {
  const { loading, stored, error, date } = result;
  const id = place.provider_id;
  if (!id) return <EmptyState title="공식 항구 코드가 없어 시간표를 연결할 수 없습니다." />;
  if (loading) return <p role="status">저장된 운항 정보를 확인하는 중입니다…</p>;
  if (error) return <Alert variant="destructive"><AlertDescription><ErrorText>{error}</ErrorText></AlertDescription></Alert>;
  if (stored?.service_date === date) {
    const table = stored.items.find(item => item.port_id === id && item.service_date === date);
    if (table) return <FerryDepartures timetable={table} query={query} name={name} />;
    if (stored.missing_port_ids.includes(id)) return <EmptyState title={name} framed description="이 날짜는 아직 수집 중입니다. 운항편이 없다는 뜻은 아닙니다. 정기 수집 후 저장 정보 새로고침으로 확인해 주세요." />;
  }
  return <EmptyState title={name} description="항구 코드와 운항일이 일치하는 시간표를 확인할 수 없습니다. 저장 정보를 새로고침해 주세요." />;
}

function ReferenceFilters({ rail, today, effectiveDate, setServiceDate, line, setLine, lines, loading, reloadReady, setReload, setView }: Pick<ReturnType<typeof useTransportReferenceList>, "rail" | "today" | "effectiveDate" | "setServiceDate" | "line" | "setLine" | "lines" | "loading" | "reloadReady" | "setReload" | "setView">) {
  return (<MapFilterBar>
      {!rail ? <MapFilterField label="운항일" htmlFor="ferry-service-date"><input id="ferry-service-date" type="date" min={today} max={seoulDate(9)} value={effectiveDate} onChange={(event) => { if (event.target.value) setServiceDate(event.target.value); }} /></MapFilterField> : <MapFilterField label="노선"><select value={line} onChange={(event) => setLine(event.target.value)}><option value="">모든 노선</option>{lines.map((name) => <option key={name}>{name}</option>)}</select></MapFilterField>}
      <Button type="button" variant="outline" disabled={!reloadReady} loading={loading} onClick={() => setReload((value) => value + 1)}>{reloadReady ? "저장 정보 새로고침" : "잠시 후 새로고침"}</Button>
      <Button type="button" variant="outline" onClick={() => setView("list")}>항구 검색·선택</Button><a className="inline-link" href="#ferry-comparison">운항편 비교</a>
      </MapFilterBar>);
}


function ReferenceComparisons({ selected, rail, effectiveDate, today, routeQuery, setRouteQuery, comparison, displayName, children }: Pick<ReturnType<typeof useTransportReferenceList>, "selected" | "rail" | "effectiveDate" | "today" | "routeQuery" | "setRouteQuery" | "comparison" | "displayName"> & Pick<NonNullable<Parameters<typeof TransportReferenceList>[0]>, "children">) {
  return (<div className="map-route-followup flex min-w-0 flex-col gap-4">
      <FerryComparisonResults selected={selected} rail={rail} effectiveDate={effectiveDate} today={today} routeQuery={routeQuery} setRouteQuery={setRouteQuery} comparison={comparison} displayName={displayName} />
      <p className="text-xs text-text-secondary">좌표가 없는 장소는 검색·선택 목록에 계속 표시됩니다. {comparison.stored?.items.length ? `저장본 최근 확인 ${dateTime(comparison.stored.items[0].fetched_at)}` : ""}</p>
      {children}
    </div>);
}


function FerryComparisonResults({ selected, rail, effectiveDate, today, routeQuery, setRouteQuery, comparison, displayName }: Pick<NonNullable<Parameters<typeof ReferenceComparisons>[0]>, "selected" | "rail" | "effectiveDate" | "today" | "routeQuery" | "setRouteQuery" | "comparison" | "displayName">) {
  return (<div id="ferry-comparison" className="flex min-w-0 flex-col gap-6" aria-live="polite">
        <a className="inline-link w-fit" href="#ferry-map">지도 작업면으로</a>
        {!selected.length ? <EmptyState description={rail ? "역을 선택하면 노선·주소·연락처를 비교할 수 있습니다." : "출발 항구를 최대 5곳 선택하세요. 선택 즉시 저장된 운항편을 비교합니다."} framed title={rail ? "역·노선 비교" : "어디에서 출발하시나요?"} /> : null}
        {!rail && selected.length ? <FerryStoredDepartures selected={selected} effectiveDate={effectiveDate} today={today} routeQuery={routeQuery} setRouteQuery={setRouteQuery} comparison={comparison} displayName={displayName} /> : null}
        {rail && selected.length ? <RailTimetables placeIds={selected.map((place) => place.id)} /> : null}
        {rail ? selected.map((place) => <section className="border-b border-border pb-6 last:border-b-0" key={place.id}><PlaceDetails place={place} showRailTimetable={false} /></section>) : null}
      </div>);
}


function FerryStoredDepartures({ effectiveDate, today, routeQuery, setRouteQuery, comparison, displayName, selected }: Pick<NonNullable<Parameters<typeof FerryComparisonResults>[0]>, "selected" | "effectiveDate" | "today" | "routeQuery" | "setRouteQuery" | "comparison" | "displayName">) {
  return (<SectionCard title={effectiveDate === today ? "오늘 운항 비교" : `${effectiveDate} 운항 비교`}>
          <FilterBar>
            <FilterField className="w-full sm:w-72" htmlFor="ferry-route-query" label="도착항·선박 검색">
              <Input id="ferry-route-query" type="search" value={routeQuery} onChange={(event) => setRouteQuery(event.target.value)} placeholder="예: 제주, 퀸" />
            </FilterField>
          </FilterBar>
          {comparison.loading ? <p className="text-xs text-text-secondary" role="status">저장된 운항 정보를 확인하는 중입니다…</p>
            : comparison.error ? <Alert variant="destructive"><AlertDescription><ErrorText>{comparison.error}</ErrorText></AlertDescription></Alert>
            : selected.map(place => <PortSchedule key={place.provider_id} place={place} name={displayName(place)} result={comparison} query={routeQuery} />)}
        </SectionCard>);
}
