"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useMemo, useRef, useState } from "react";
import {
  CallExplorer, LogExplorer, OpsJsonButton, OpsLogConsole, OpsLiveBadge, OpsScreenFallback, OutboundCallTable,
  RequestExplorer, RequestTimeline, createOpsLogTailFeed, isValidRequestId, logTailFilter, useOpsLive,
  type OpsCallRecord, type OpsInboundRequestRecord, type OpsLiveResume, type OpsLiveSubscription,
  type OpsLogPageRequest, type OpsLogRecord, type OpsLogSnapshot, type OpsOutboundTargetStats,
  type OpsPageRequest, type OpsTimelineItem,
} from "@kor-travel/ui/ops";

import { getOpsTicket, opsHref, pageFrom, pollOps, query, readOps } from "@/lib/ops-console-client";
import { loadTransportLogs, loadTransportTimeline } from "@/lib/ops-log-console";
import { Button } from "./ui/button";
import { useOpsLinks } from "./ops-menu";
import { useOpsResource } from "./ops-console-resource";

const requestHref = (id: string) => opsHref("request", id);
function useExplorerLinks() {
  const links = useOpsLinks();
  return { requestHref: links.request, runHref: links.run, callHref: links.call };
}

async function fetchOutbound(signal: AbortSignal) {
  const { data, meta } = await readOps<{ items: OpsOutboundTargetStats[]; window_from: string; window_to: string }>("calls/outbound", signal);
  return { data: { targets: data.items, window_from: data.window_from, window_to: data.window_to }, sources: meta.sources };
}

async function fetchCalls({ cursor, pageSize, filters }: OpsPageRequest & { filters: { target: string | null } }, signal: AbortSignal) {
  return pageFrom(await readOps<{ items: OpsCallRecord[] }>(
    `calls/outbound/list${query({ cursor, page_size: pageSize, target: filters.target })}`, signal));
}
async function fetchInbound({ cursor, pageSize }: OpsPageRequest, signal: AbortSignal) {
  return pageFrom(await readOps<{ items: OpsInboundRequestRecord[] }>(
    `calls/inbound${query({ cursor, page_size: pageSize })}`, signal));
}

export function Calls() {
  const links = useExplorerLinks();
  return <CallExplorer {...links} fetchOutbound={fetchOutbound} fetchCalls={fetchCalls} fetchInbound={fetchInbound} />;
}

type Receipt = { id: number; source: string; endpoint: string; received_at: string; parse_status: string; status_code: number | null };
export function Call({ id }: { id: string }) {
  const links = useExplorerLinks();
  const result = useOpsResource<OpsCallRecord & { raw_responses: Receipt[] }>(`calls/${encodeURIComponent(id)}`);
  if (!result.data) return <OpsScreenFallback {...result} slot="transport-call" />;
  return <>
    <h2>호출 상세</h2>
    <OutboundCallTable {...links} calls={[result.data]} />
    <h3>원천 응답</h3>
    {result.data.raw_responses.length ? <ul>{result.data.raw_responses.map(row =>
      <li key={row.id}>{row.source} · #{row.id} · {row.parse_status} <OpsJsonButton value={row} /></li>)}</ul>
      : <p>연결된 원천 응답이 없습니다.</p>}
  </>;
}

export function Requests({ id }: { id: string }) {
  const links = useOpsLinks();
  const router = useRouter();
  const valid = isValidRequestId(id);
  const { data, error, meta, loading, onRetry } = useOpsResource<{ items: OpsTimelineItem[] }>(
    valid ? `timeline/${encodeURIComponent(id)}` : null);
  return <>
    <RequestExplorer key={id} defaultValue={id} onOpen={value => router.push(requestHref(value))} />
    {id && !valid && <p role="alert">요청 ID 형식을 확인해 주세요.</p>}
    {valid && <RequestTimeline data={data && { ...data, request_id: id }} sources={meta?.sources}
      isLoading={loading} isError={!!error} onRetry={onRetry} refHref={item => {
        if (item.kind === "call") return links.call?.(item.ref);
        if (item.kind === "run_event") return links.run?.(item.ref);
        if (item.kind === "log") return opsHref("logs", id);
        if (item.kind === "action") return links.action?.(item.ref);
        return null;
      }} />}
  </>;
}

export function Logs({ id, liveUrl, liveEnabled }: { id: string; liveUrl: string | null; liveEnabled: boolean }) {
  const [live, setLive] = useState(false);
  if (id && !isValidRequestId(id)) return <p role="alert">요청 ID 형식을 확인해 주세요.</p>;
  const canStream = liveEnabled && !id;
  return <>
    <div className="flex flex-wrap items-center justify-end gap-3">
      <Link className="underline" href={requestHref(id)}>요청 추적</Link>
      {canStream && <Button type="button" variant="outline" aria-pressed={live}
        onClick={() => setLive(value => !value)}>실시간 로그</Button>}
    </div>
    {canStream && live ? <LiveLogs liveUrl={liveUrl} /> : <OpsLogConsole
      initialRequestId={id || undefined} loadLogs={loadTransportLogs} loadTimeline={loadTransportTimeline}
      requestNote="요청 기록은 일부만 저장되므로 실제 요청 수와 다를 수 있습니다." />}
  </>;
}

function LiveLogs({ liveUrl }: { liveUrl: string | null }) {
  const links = useExplorerLinks();
  const [feed] = useState(createOpsLogTailFeed);
  const [snapshot, setSnapshot] = useState<OpsLogSnapshot | null>(null);
  const [refreshKey, refresh] = useState(0);
  const reset = useRef<OpsLiveResume | null>(null);
  const replay = useMemo<OpsLiveSubscription[]>(() => snapshot?.filters.source === "system" &&
    snapshot.liveCursor != null && snapshot.ledgerId ? [{
      name: "system", topic: "log.tail", filter: logTailFilter(snapshot.filters), since: snapshot.liveCursor, ledgerId: snapshot.ledgerId,
    }] : [], [snapshot]);

  const live = useOpsLive({
    ...(liveUrl ? { url: liveUrl, getTicket: getOpsTicket } : { transport: "polling" as const }),
    poll: pollOps, subs: replay, enabled: replay.length > 0,
    onEvent: (_name, event) => feed.push(event),
    onReset: (_name, _reason, resume) => { reset.current = resume; refresh(key => key + 1); },
  });
  const onSnapshot = useCallback((next: OpsLogSnapshot) => {
    if (next.liveCursor != null && next.ledgerId) {
      reset.current?.(next.liveCursor, next.ledgerId);
      reset.current = null;
    }
    setSnapshot(previous => previous?.liveCursor === next.liveCursor && previous?.ledgerId === next.ledgerId &&
      previous?.filters.source === next.filters.source && previous?.filters.min_level === next.filters.min_level ? previous : next);
  }, []);
  const fetchPage = useCallback(async ({ filters, cursor, pageSize }: OpsLogPageRequest, signal: AbortSignal) =>
    pageFrom(await readOps<{ items: OpsLogRecord[] }>(`logs${query({
      ...filters, cursor, page_size: pageSize, min_level: filters.source === "system" ? filters.min_level : null,
    })}`, signal)), []);
  return <>
    {replay.length > 0 && <OpsLiveBadge state={live.state} lastUpdatedAt={live.lastEventAt} />}
    <LogExplorer {...links} fetchPage={fetchPage} sources={["system", "request", "audit"]}
      live={feed} liveState={live.state} lastEventAt={live.lastEventAt}
      onSnapshot={onSnapshot} refreshKey={refreshKey} />
  </>;
}
