"use client";

import { MapLogout } from "./map-session";
import { failureRequestId } from "@/lib/failure-text";
import { RequestIdNote } from "@kor-travel/ui/request-id-note";
import dynamic from "next/dynamic";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, ChevronUp, List, X, ZapIcon } from "lucide-react";
import { Toast } from "@kor-travel/toast";
import { dismissTopLayer, useBackDismiss } from "@kor-travel/ui/back-dismiss";
import { DetailSheet, DetailSheetHandle } from "@kor-travel/ui/detail-sheet";
import { MapStatusOverlay } from "@kor-travel/ui/map-engine";
import {
  MAP_SHELL_WIDE, MapListSheet, MapRows, MapSearchResults, MapShell, MapShellBody, MapShellChip, MapShellChips, MapShellSearch, MapShellTop, useMapSheet,
} from "@kor-travel/ui/map-shell";
import { shareText } from "@kor-travel/ui/share-text";
import { useDetailSheetSwipe } from "@kor-travel/ui/sheet-swipe";
import { useMediaQuery } from "@kor-travel/ui/use-media-query";
import {
  byDistance, countsText, detailPath, EV_SPEEDS, isStale, itemOf, mapPath, MIN_QUERY, publicEvError, readDetail, readMap, readSearch, searchPath,
  stationFromQuery, stationQuery, statusNote, wouldMove, type EvItem, type EvMap, type EvSearch, type EvSpeed, type EvView,
} from "@/lib/public-ev";
import { SIDE_DETAIL, SIDE_INSET } from "@/lib/side-detail";
import { useMapTrail } from "@/lib/use-map-trail";
import { useSteady } from "@/lib/use-steady";
import { useNow, usePublicEv, type Loaded } from "@/lib/use-public-ev";
import { StationDetail } from "./public-ev-detail";
import { MapTrailChip, MapTrailLayers } from "./map-trail";
import type { Camera } from "./public-ev-map";
import { SpeedMark, StationRow, UpdateInfo } from "./public-ev-parts";
import "./public-ev.css";

const EvMapView = dynamic(() => import("./public-ev-map"), { ssr: false, loading: () => <div className="kt-map-shell-map"><MapStatusOverlay state="loading" /></div> });
const TITLE = "전기차 충전소 지도";
/** 서버가 상태를 받는 간격과 같다. */
const REFRESH_MS = 5 * 60_000;
/** 휴대폰에서 목록 시트의 높이. */
const LIST_HEIGHT = 320;
const ALL: readonly EvSpeed[] = EV_SPEEDS.map(({ speed }) => speed);

/** 연 곳. 목록이나 지도에서 눌렀으면 상세가 오기 전에도 이름과 자리를 안다. */
type Opened = { id: string; item?: EvItem };
/** 지도를 옮기는 부탁. `center`가 없으면 연 곳의 좌표가 올 때 옮긴다. */
type Ask = { turn: number; minZoom: number; center?: [number, number]; byHand?: boolean };
const STATION_ZOOM = 14;
const ME_ZOOM = 14;

/** 연 충전소를 주소와 제목에 남긴다. 첫 렌더는 주소를 읽기 전이라 건너뛴다. */
function useAddress(id: string | undefined, name: string | undefined) {
  const ready = useRef(false);
  useEffect(() => {
    if (!ready.current) { ready.current = true; return; }
    document.title = name ? `${name} | ${TITLE}` : TITLE;
    const next = window.location.pathname + stationQuery(id);
    if (next !== window.location.pathname + window.location.search) window.history.replaceState(window.history.state, "", next);
  }, [id, name]);
}

function useOpened() {
  const [opened, setOpened] = useState<Opened>();
  const [ask, setAsk] = useState<Ask>({ turn: 0, minZoom: STATION_ZOOM });
  const move = useCallback((center: [number, number] | undefined, minZoom: number, byHand = false) => setAsk(({ turn }) => ({ turn: turn + 1, center, minZoom, byHand })), []);
  const open = useCallback((item: EvItem) => {
    setOpened({ id: item.station_id, item });
    move([item.longitude, item.latitude], STATION_ZOOM);
  }, [move]);
  const close = useCallback(() => setOpened(undefined), []);
  // 공유한 주소로 받은 충전소를 연다. 서버가 만든 첫 화면에는 주소가 없어 브라우저에서 읽는다.
  useEffect(() => {
    const id = stationFromQuery(window.location.search);
    if (id) setOpened({ id });
  }, []);
  return { opened, ask, move, open, close };
}

function summaryOf(map: Loaded<EvMap>, speeds: readonly EvSpeed[], stale: boolean) {
  if (!speeds.length) return "충전 속도를 골라 주세요.";
  if (map.error) return publicEvError(map.error);
  if (!map.data || map.late) return "불러오는 중입니다.";
  const { stations, chargers, available } = map.data.counts;
  if (!stations) return countsText(map.data.counts, stale);
  return <>
    <span className="sr-only">충전소 </span><strong>{stations.toLocaleString("ko-KR")}</strong>곳, 충전기 <strong>{chargers.toLocaleString("ko-KR")}</strong><span className="sr-only">대</span>
    {!stale && <>, 대기 <strong>{available.toLocaleString("ko-KR")}</strong><span className="sr-only">대</span></>}
  </>;
}

const answerOf = ({ fresh, error }: Loaded<EvMap>) => !fresh ? "waiting" : error ? "failed" : "ready";

/** 충전소가 많아 묶음만 받았을 때는 서버가 고른 가까운 곳을 보인다. */
function rowsOf(data: EvMap | null, view: EvView | null, me: [number, number] | null) {
  if (!data || !view) return [];
  return byDistance(data.items.length ? data.items : data.nearest, me ?? view.center);
}

function resultText({ data, error, fresh }: Loaded<EvSearch>, query: string) {
  if ([...query].length < MIN_QUERY) return "두 글자부터 찾습니다.";
  if (error) return publicEvError(error);
  if (!data || !fresh) return "찾는 중입니다.";
  if (!data.items.length) return `'${query}'에 맞는 곳이 없습니다.`;
  return data.truncated ? `${data.items.length}곳까지 보여 줍니다. 이름을 더 적어 보세요.` : `${data.items.length}곳`;
}

function SpeedChips({ speeds, onChange }: { speeds: readonly EvSpeed[]; onChange: (speeds: readonly EvSpeed[]) => void }) {
  const toggle = (speed: EvSpeed) => onChange(ALL.filter(value => (value === speed) !== speeds.includes(value)));
  return <MapShellChips label="충전 속도">{EV_SPEEDS.map(({ speed, name }) =>
    <MapShellChip key={speed} pressed={speeds.includes(speed)} mark={<SpeedMark speed={speed} />} onClick={() => toggle(speed)}>{name}</MapShellChip>)}</MapShellChips>;
}

function useNotice() {
  const [notice, setNotice] = useState({ id: 0, text: "" });
  const say = useCallback((text: string) => setNotice(last => ({ id: last.id + 1, text })), []);
  const clear = () => setNotice(last => ({ ...last, text: "" }));
  const element = notice.text ? <Toast.Root key={notice.id} className="ev-toast" onOpenChange={open => { if (!open) clear(); }}><Toast.Description>{notice.text}</Toast.Description></Toast.Root> : null;
  return { element, say };
}

async function share(title: string, say: (text: string) => void) {
  const url = window.location.href;
  const result = await shareText({ title, url }, url);
  if (result === "copied") say("주소를 복사했습니다.");
  if (result === "failed") say("공유하지 못했습니다. 주소창의 주소를 복사해 주세요.");
}

/** 검색어. 지우면 `key`가 바뀌어 입력칸도 비운다. */
function useQuery() {
  const [query, setQuery] = useState({ text: "", key: 0 });
  const change = useCallback((text: string) => setQuery(last => ({ ...last, text })), []);
  const clear = useCallback(() => setQuery(last => ({ text: "", key: last.key + 1 })), []);
  return { query: query.text, queryKey: query.key, change, clear };
}

/** 다시 묻는 동안 단추가 사라진다. 늘 있는 바깥 상자로 초점을 먼저 옮겨 키보드로 이어 쓰게 한다. */
function Retry({ of }: { of: Pick<Loaded<unknown>, "error" | "retry"> }) {
  const box = useRef<HTMLDivElement>(null);
  const again = () => { box.current?.focus({ preventScroll: true }); of.retry(); };
  const requestId = failureRequestId(of.error);
  return <div ref={box} tabIndex={-1} className="ev-retry-box">
    {of.error ? <button type="button" className="kt-map-tag ev-retry" onClick={again}>다시 시도</button> : null}
    {requestId ? <RequestIdNote id={requestId} /> : null}
  </div>;
}

function ListHead({ map, speeds, stale, folded, toggle, dismiss, now }: { now: number; folded: boolean; toggle: () => void; dismiss: () => void; map: Loaded<EvMap>; speeds: readonly EvSpeed[]; stale: boolean }) {
  return <>
    <div className="ev-list-bar">
      <p className="kt-map-quiet" role="status">{summaryOf(map, speeds, stale)}</p>
      {map.data && <UpdateInfo note={statusNote(map.data.status_received_at, now) + (map.data.clusters.length ? ` 지도 가운데에서 가까운 ${map.data.nearest.length}곳만 보입니다. 확대하면 모두 나옵니다.` : "")} />}
      <button type="button" aria-label={folded ? "충전소 목록 펼치기" : "충전소 목록 접기"} aria-expanded={!folded} onClick={toggle}>
        {folded ? <ChevronUp aria-hidden /> : <ChevronDown aria-hidden />}
      </button>
      <button type="button" aria-label="충전소 목록 닫기" onClick={dismiss}><X aria-hidden /></button>
    </div>
    {!folded && <Retry of={map} />}
  </>;
}

function NearRows({ rows, from, stale, chosenId, onSelect }: { rows: ReturnType<typeof rowsOf>; from: string; stale: boolean; chosenId?: string; onSelect: (item: EvItem) => void }) {
  if (!rows.length) return null;
  return <><p className="sr-only">{from}에서 가까운 순서입니다.</p>
    <MapRows>{rows.map(({ item, meters }) => <StationRow key={item.station_id} item={item} meters={meters} stale={stale} chosen={item.station_id === chosenId} onSelect={onSelect} />)}</MapRows></>;
}

function Results({ query, hidden, now, chosenId, onSelect }: { query: string; hidden: boolean; now: number; chosenId?: string; onSelect: (item: EvItem) => void }) {
  const found = usePublicEv(searchPath(query), readSearch);
  const stale = isStale(found.data?.status_received_at, now);
  return <MapSearchResults open={query !== ""} label="검색 결과" status={resultText(found, query)} hidden={hidden}>
    <Retry of={found} />
    <MapRows>{found.data?.items.map(item => <StationRow key={item.station_id} item={item} stale={stale} chosen={item.station_id === chosenId} onSelect={onSelect} />)}</MapRows>
  </MapSearchResults>;
}

/** 상세가 없을 때의 Escape. 뒤로 가기처럼 마지막에 연 것 하나를 닫는다. 상세의 Escape는 상세 시트가 받는다. */
function useEscape(enabled: boolean, searching: boolean) {
  useEffect(() => {
    if (!enabled) return;
    const close = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing) return;
      // 결과가 열리기 전의 검색칸에서는 적던 글자만 브라우저가 지운다.
      if (!searching && event.target instanceof Element && event.target.closest("input")) return;
      dismissTopLayer();
    };
    document.addEventListener("keydown", close);
    return () => document.removeEventListener("keydown", close);
  }, [enabled, searching]);
}

/** 지도와 함께 되돌릴 상태. `detail`은 떠날 때 열려 있던 상세다. */
type Left = { me: [number, number] | null; detail?: string };

/** 앱이 지도를 옮기기 직전의 자리. 묶음 확대와 내 위치는 한 단계씩 남기고, 상세는 닫을 때 열기 전 자리로 함께 돌아간다. */
function useEvTrail(me: Left["me"], setMe: (me: Left["me"]) => void, detail: string | undefined) {
  const state = useMemo((): Left => ({ me, detail }), [me, detail]);
  // 다른 상세로 바꾸면서 치우는 단계는 내 위치를 지우지 않는다.
  const trail = useMapTrail(state, left => { if (!detail || detail === left.detail) setMe(left.me); });
  const { spots, back, settle, remember, leave, map } = trail;
  const left = spots.at(-1)?.with.detail;
  useLayoutEffect(() => {
    // 상세를 바꿨으면 앞 상세에서 옮긴 단계를 치운다. 남기면 뒤로 가기가 이미 없는 상세의 자리로 간다.
    if (detail && left && left !== detail) back();
    else settle(detail !== undefined);
  }, [detail, left, spots, back, settle]);
  // 주소로 연 상세는 열기 전 자리가 없다. 거기서 처음 옮기는 자리를 대신 삼아, 닫을 때 남긴 단계도 치워지게 한다.
  const step = () => { if (detail) remember(); leave(); };
  return {
    trail,
    remember: () => { if (!detail) remember(); },
    step,
    // 지도가 실제로 움직일 때만 남겨 눌러도 변화가 없는 단계를 만들지 않는다.
    stepTo: (center: [number, number], minZoom: number, bottom: number, left: number) => {
      if (map.current && wouldMove(map.current, center, minZoom, bottom, left)) step();
    },
  };
}

/** 닫은 뒤 초점이 갈 곳. 목록에서 열었으면 그 줄이고, 줄이 사라졌거나 지도와 주소로 열었으면 지도다. */
function useFocusReturn(searching: boolean) {
  const row = useRef<string>(undefined);
  const target = () => {
    const mark = row.current && document.querySelector(`${searching ? ".kt-map-shell-results" : ".kt-map-shell-list"} [data-station="${CSS.escape(row.current)}"]`);
    const button = mark ? mark.closest("button") : null;
    // 상세를 보는 동안 지도가 옮겨져 순서가 바뀌었을 수 있다. 그 줄이 보이게 한다.
    button?.scrollIntoView({ block: "nearest" });
    return button ?? document.querySelector<HTMLElement>(".kt-map-shell-map");
  };
  return { target, from: (id?: string) => { row.current = id; } };
}

/** 연 충전소의 상세와 지도를 옮길 자리. 상세가 오기 전에는 눌렀던 자료를 쓴다. */
function useStation(opened: Opened | undefined, ask: Ask, beat: number) {
  const detail = usePublicEv(opened ? detailPath(opened.id) : null, readDetail, beat);
  const loaded = detail.fresh ? detail.data : null;
  const chosen = useMemo(() => loaded ? itemOf(loaded) : opened?.item ?? null, [loaded, opened]);
  const name = loaded?.item.name || opened?.item?.name;
  useAddress(opened?.id, name);
  const camera = useMemo((): Camera | null => {
    const center = ask.center ?? (chosen ? [chosen.longitude, chosen.latitude] as [number, number] : null);
    return center && { turn: ask.turn, minZoom: ask.minZoom, center, byHand: ask.byHand };
  }, [ask, chosen]);
  return { detail, loaded, chosen: opened ? chosen : null, name, camera };
}

function useEvList(wide: boolean, listed: boolean, detailOpen: boolean, searching: boolean) {
  const [mode, setMode] = useState<"open" | "folded" | "closed">("open");
  const [expanded, setExpanded] = useState(false);
  const { sheet: normalHeight, cover, onFrameChange } = useMapSheet({ wide, listed, detailOpen, height: LIST_HEIGHT });
  const folded = mode === "folded";
  const closed = mode === "closed";
  const sheet = wide || closed ? 0 : folded ? 68 : normalHeight;
  // 화면을 돌려 넓어지면 펼침을 끈다. 켜 두면 다시 좁아질 때 상세보다 나중에 연 것이 되어 뒤로 가기가 헛돈다.
  if (wide && expanded) setExpanded(false);
  const show = () => setMode("open");
  const hide = (next: "closed" | "folded") => { setExpanded(false); setMode(next); };
  useBackDismiss({ open: expanded && !wide, onDismiss: () => setExpanded(false) });
  return {
    sheet, cover: detailOpen ? cover : sheet, behind: !wide && (searching || expanded), onFrameChange, folded, closed, expanded, show,
    onExpandedChange: (next: boolean) => { if (next) show(); setExpanded(next); },
    toggle: () => folded ? show() : hide("folded"),
    dismiss: () => hide("closed"),
  };
}

/** 목록에 보일 줄과 상태. 넓은 화면은 상세가 목록 옆에 뜨고, 그보다 좁으면 상세가 목록의 자리를 덮는다. */
function useListed(live: { rows: ReturnType<typeof rowsOf>; map: Loaded<EvMap> }, opened: Opened | undefined, scope: string) {
  const wide = useMediaQuery(SIDE_DETAIL), beside = opened !== undefined && wide;
  // 지도를 직접 움직인 횟수. 상세를 옆에 두고 볼 때 목록을 새로 고칠지 정한다.
  const [hand, setHand] = useState(0);
  const steady = useSteady(live, { open: beside, keep: wide, turn: opened, hand, scope, loading: live.map.late || !live.map.fresh || Boolean(live.map.error) });
  return {
    ...steady, covered: opened !== undefined && !beside, leftInset: beside ? SIDE_INSET : 0,
    moved: (byHand: boolean) => { if (byHand) setHand(count => count + 1); },
  };
}

export function PublicEv() {
  const wide = useMediaQuery(MAP_SHELL_WIDE);
  const now = useNow();
  const [startedAt] = useState(now);
  const beat = Math.floor((now - startedAt) / REFRESH_MS);
  const [speeds, setSpeeds] = useState(ALL);
  const [view, setView] = useState<EvView | null>(null);
  const [me, setMe] = useState<[number, number] | null>(null);
  const { query, queryKey, change, clear } = useQuery();
  const { opened, ask, move, open, close } = useOpened();
  const { element: notice, say } = useNotice();
  const searching = query.length > 0;

  const path = mapPath(view, speeds);
  const map = usePublicEv(path, readMap, beat);
  const { detail, loaded, chosen, name, camera } = useStation(opened, ask, beat);
  const stale = isStale(map.data?.status_received_at, now);
  const chosenStale = isStale((loaded ?? map.data)?.status_received_at, now);
  const near = useMemo(() => rowsOf(map.data, view, me), [map.data, view, me]);
  const { rows, map: listed, covered, leftInset, moved } = useListed({ rows: near, map }, opened, `${speeds.join()}|${beat}`);

  // 뒤로 가기는 상세, 검색 결과, 펼친 목록, 지도 순서로 닫는다.
  // 조회에 실패해도 목록 시트의 높이를 지킨다. 높이가 바뀌면 지도 범위가 바뀌어 다시 조회하고, 실패와 조회가 되풀이된다.
  const list = useEvList(wide, speeds.length > 0, opened !== undefined, searching);
  useBackDismiss({ open: searching, onDismiss: clear });
  useEscape(opened === undefined, searching);
  const { trail, step, stepTo, remember } = useEvTrail(me, setMe, opened?.id);
  const { target, from } = useFocusReturn(searching);
  const [detailExpanded, setDetailExpanded] = useState(false);
  const swipe = useDetailSheetSwipe({
    contentKey: opened?.id,
    enabled: opened !== undefined && !wide, onClose: close, expanded: detailExpanded, onExpandedChange: setDetailExpanded,
    fullHeight: sheet => parseFloat(getComputedStyle(sheet).maxHeight),
  });

  const { sheet, cover, onFrameChange, folded, closed, expanded } = list;
  // 이미 고른 표식을 다시 누르면 처음 연 줄을 잊지 않는다.
  const select = (item: EvItem) => { setDetailExpanded(false); if (item.station_id !== opened?.id) from(); remember(); open(item); };
  const selectRow = (item: EvItem) => { select(item); from(item.station_id); };
  // 상세를 연 채 다른 말로 찾으면 상세를 닫고 결과를 보인다.
  const onQuery = (next: string) => { if (next) close(); change(next); };

  return <Toast.Provider swipeDirection="down" duration={4000}>
    {/* 상세보다 먼저 두어, 함께 그려질 때 뒤로 가기가 상세부터 닫게 한다. */}
    <MapTrailLayers spots={trail.spots} onBack={trail.back} />
    <MapShell className="ev-view" sheet={sheet} detailOpen={opened !== undefined} panel={<>
      <MapShellTop title={<><ZapIcon aria-hidden="true" />{TITLE}</>}>
        <div className="ev-search-session"><MapShellSearch label="충전소 찾기" placeholder="충전소명, 주소, 운영사 또는 ID" value={query} resetKey={queryKey} maxLength={100} onCommit={onQuery} onClear={clear} /><MapLogout /></div>
        {!covered && (wide || !searching) ? <SpeedChips speeds={speeds} onChange={setSpeeds} /> : null}
      </MapShellTop>
      <MapShellBody>
        {closed && !covered && !searching && <button type="button" className="ev-show-list" onClick={list.show}><List aria-hidden />충전소 목록</button>}
        <MapListSheet label="이 화면의 충전소" expanded={expanded} onExpandedChange={list.onExpandedChange} hidden={closed || covered || searching} stale={listed.late} onFrameChange={onFrameChange}
          head={<ListHead now={now} map={listed} speeds={speeds} stale={stale} folded={folded}
            toggle={list.toggle} dismiss={list.dismiss} />}>
          {!folded && <NearRows rows={rows} from={me ? "내 위치" : "지도 가운데"} stale={stale} chosenId={opened?.id} onSelect={selectRow} />}
        </MapListSheet>
        <Results query={query} hidden={covered} now={now} chosenId={opened?.id} onSelect={selectRow} />
        <DetailSheet {...swipe} open={opened !== undefined} finalFocus={target} dockedQuery={MAP_SHELL_WIDE} className="kt-map-shell-detail">
          <DetailSheetHandle><span /></DetailSheetHandle>
          <StationDetail loaded={detail} name={name} now={now} onShare={title => void share(title, say)} />
        </DetailSheet>
      </MapShellBody>
    </>}>
      <EvMapView data={map.data} path={path} answer={answerOf(map)} chosen={chosen} chosenId={opened?.id}
        stale={stale} chosenStale={chosenStale} me={me} listInset={sheet} coverInset={cover} leftInset={leftInset} camera={camera} onView={(next, byHand) => { setView(next); moved(byHand); }} onSelect={select}
        trail={trail} onLeave={step} searching={searching}
        onLocate={center => { stepTo(center, ME_ZOOM, cover, leftInset); setMe(center); move(center, ME_ZOOM, true); }} say={say} />
      {trail.spots.length > 0 && !list.behind && <div className="ev-trail-slot"><MapTrailChip className="ev-trail" onBack={trail.back} /></div>}
    </MapShell>
    {notice}
    <Toast.Viewport className="ev-toast-viewport" label="알림 ({hotkey})" />
  </Toast.Provider>;
}
