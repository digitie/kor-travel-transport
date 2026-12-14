"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useMemo, useRef, useState } from "react";
import {
  CallExplorer, LogExplorer, OpsJsonButton, OpsLogConsole, OpsLiveRejection, OpsScreenFallback, OutboundCallTable,
  RequestExplorer, RequestTimeline, createOpsLogTailFeed, isValidRequestId, logTailFilter, useOpsLive,
  type OpsLiveResume, type OpsLiveSubscription,
  type OpsLogPageRequest, type OpsLogRecord, type OpsLogSnapshot,
} from "@kor-travel/ui/ops";

import { fetchCalls, fetchInbound, fetchOutbound, loadCall } from "@/lib/ops-calls";
import { getOpsTicket, opsHref, pageFrom, pollOps, query, readOps } from "@/lib/ops-console-client";
import { loadTransportLogs, loadTransportTimeline } from "@/lib/ops-log-console";
import { Button } from "./ui/button";
import { useOpsLinks } from "./ops-menu";
import { useOpsQuery } from "./ops-console-resource";

const requestHref = (id: string) => opsHref("request", id);
function useExplorerLinks() {
  const links = useOpsLinks();
  return { requestHref: links.request, runHref: links.run, callHref: links.call };
}

export function Calls() {
  const links = useExplorerLinks();
  return <>
    <p className="text-xs text-text-secondary">
      최근 24시간 동안 호출이 많았던 대상부터 최대 200개를 집계합니다. 인바운드 요청은 저장된 표본으로, 전체 요청 수와 다를 수 있습니다.
    </p>
    <CallExplorer {...links} fetchOutbound={fetchOutbound} fetchCalls={links.callHref ? fetchCalls : undefined}
      fetchInbound={fetchInbound} />
  </>;
}

export function Call({ id }: { id: string }) {
  const links = useExplorerLinks();
  const result = useOpsQuery(id, loadCall);
  if (!result.data) return <OpsScreenFallback {...result} slot="transport-call" />;
  return <>
    <h2>호출 상세</h2>
    <div className="transport-call-detail">
      <OutboundCallTable requestHref={links.requestHref} runHref={links.runHref} calls={[result.data.call]} />
    </div>
    <h3>원천 응답</h3>
    {result.data.receipts.length ? <ul>{result.data.receipts.map(row =>
      <li key={row.id}>{row.source} · #{row.id} · {row.parse_status} <OpsJsonButton value={row} /></li>)}</ul>
      : <p>연결된 원천 응답이 없습니다.</p>}
  </>;
}

export function Requests({ id }: { id: string }) {
  const links = useOpsLinks();
  const router = useRouter();
  const valid = isValidRequestId(id);
  const { data, error, meta, loading, onRetry } = useOpsQuery(valid ? id : null, loadTransportTimeline);
  return <>
    <RequestExplorer key={id} defaultValue={id} onOpen={value => router.push(requestHref(value))} />
    {id && !valid && <p role="alert">요청 ID 형식을 확인해 주세요.</p>}
    {valid && <RequestTimeline data={data} sources={meta?.sources}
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
      scopeNote="감사 기록은 본인의 작업만 표시합니다."
      requestNote="요청 기록은 저장된 표본으로, 전체 요청 수와 다를 수 있습니다."
      searchLimitNote="검색 후보 1만 건을 확인했습니다. 기간을 줄이거나 원천이나 최소 수준을 선택해 주세요." />}
  </>;
}

function LiveLogs({ liveUrl }: { liveUrl: string | null }) {
  const links = useExplorerLinks();
  const [feed] = useState(createOpsLogTailFeed);
  const [snapshot, setSnapshot] = useState<OpsLogSnapshot | null>(null);
  const [refreshKey, refresh] = useState(0);
  const [rejection, setRejection] = useState<string | null>(null);
  const reset = useRef<OpsLiveResume | null>(null);
  const replay = useMemo<OpsLiveSubscription[]>(() => snapshot?.filters.source === "system" &&
    snapshot.liveCursor != null && snapshot.ledgerId ? [{
      name: "system", topic: "log.tail", filter: logTailFilter(snapshot.filters), since: snapshot.liveCursor, ledgerId: snapshot.ledgerId,
    }] : [], [snapshot]);

  const live = useOpsLive({
    ...(liveUrl ? { url: liveUrl, getTicket: getOpsTicket } : { transport: "polling" as const }),
    poll: pollOps, subs: replay, enabled: replay.length > 0 && !rejection,
    onEvent: (_name, event) => feed.push(event),
    onReset: (_name, reason, resume) => {
      if (reason.startsWith("error:")) {
        setRejection(reason);
        return;
      }
      reset.current = resume;
      refresh(key => key + 1);
    },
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
    <OpsLiveRejection reason={rejection} />
    <LogExplorer {...links} fetchPage={fetchPage} sources={["system", "request", "audit"]}
      live={rejection ? undefined : feed} liveState={!rejection && replay.length ? live.state : undefined} lastEventAt={live.lastEventAt}
      onSnapshot={onSnapshot} refreshKey={refreshKey} />
  </>;
}
