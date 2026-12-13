"use client";

import Link from "next/link";
import { useState } from "react";
import {
  DagsterCatalog, DatasetFreshness, FailureInbox, FailureSignatureDetail, JobDetail,
  RunDetail, ScheduleBoard, isOpsLogLevel,
  type FailureInboxFilters, type OpsActionHandlers, type OpsActionStateStore, type OpsRunEvent,
} from "@kor-travel/ui/ops";

import { describeCollectionEvent, type CollectionEvent } from "@/lib/dagster-failure-diagnostics";
import { failurePagePath, query } from "@/lib/ops-console-client";
import {
  catalog, dataset, failure, jobDetail, runDetail, runItems, schedules, visibleFailures,
  type RunList, type TransportCatalog, type TransportDataset, type TransportFailure, type TransportJob,
  type TransportRun, type TransportSchedule,
} from "@/lib/ops-console-model";
import { useFailureResource, type FailureLive } from "./ops-failure-resource";
import { useOpsLinks } from "./ops-menu";
import { useOpsResource } from "./ops-console-resource";

export type ActionProps = { actions: OpsActionHandlers; actionStore: OpsActionStateStore };
const dagster = ["dagster"];

function refreshAfterAction(props: ActionProps, refresh: () => void): ActionProps {
  return { ...props, actions: { ...props.actions, onResult: (response, intent) => {
    props.actions.onResult?.(response, intent);
    if (response.result === "accepted" || response.result === "unchanged") refresh();
  } } };
}

export function Catalog() {
  const links = useOpsLinks();
  const { data, ...state } = useOpsResource<TransportCatalog>("dagster/catalog");
  return <DagsterCatalog {...state} data={data && catalog(data)} links={links} listSources={dagster} />;
}

export function Job({ id, ...actions }: ActionProps & { id: string }) {
  const links = useOpsLinks();
  const { data, ...state } = useOpsResource<TransportJob>(`dagster/jobs/${encodeURIComponent(id)}`);
  const [cursor, setCursor] = useState<string | null>(null);
  const [pageSize, setPageSize] = useState(25);
  const runs = useOpsResource<RunList>(`dagster/runs${query({ job_key: id, cursor, page_size: pageSize })}`);
  return <JobDetail {...state} {...refreshAfterAction(actions, state.onRetry)} data={data && jobDetail(data)} links={links} runs={{
    items: runItems(runs.data?.items ?? []), nextCursor: runs.meta?.page?.next_cursor, hasPrev: cursor !== null,
    onFirst: () => setCursor(null), onNext: setCursor, pageSize,
    onPageSize: size => { setPageSize(size); setCursor(null); }, ...pickStatus(runs),
  }} />;
}

function pickStatus({ loading, error, onRetry }: ReturnType<typeof useOpsResource>) {
  return { loading, error, onRetry };
}

type Events = { items: (CollectionEvent & { at: string | null; level: string; event_type: string | null; step_key: string | null })[] };
type Stall = { stalled: boolean | null };
export function Run({ id, ...actions }: ActionProps & { id: string }) {
  const links = useOpsLinks();
  const path = `dagster/runs/${encodeURIComponent(id)}`;
  const { data, ...state } = useOpsResource<TransportRun>(path);
  const stall = useOpsResource<Stall>(`${path}/stall`);
  const [cursor, setCursor] = useState<string | null>(null);
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [stepKey, setStepKey] = useState<string | null>(null);
  const [pageSize, setPageSize] = useState(25);
  const events = useOpsResource<Events>(`${path}/events${query({
    cursor, step_key: stepKey, errors_only: errorsOnly, page_size: pageSize,
  })}`);
  const items = events.data?.items.flatMap((row, index): OpsRunEvent[] => row.at && isOpsLogLevel(row.level) ? [{
    ...row, at: row.at, level: row.level, event: row.event_type ?? row.event_kind ?? "",
    message: describeCollectionEvent(row) ?? row.message,
    log_id: `${row.at}:${row.step_key ?? ""}:${index}`,
  }] : []) ?? [];
  const detail = data && runDetail(data);
  return <RunDetail {...state} {...refreshAfterAction(actions, state.onRetry)} data={detail}
    error={data && !detail ? "이 실행 상태의 상세를 표시할 수 없습니다." : state.error}
    links={links}
    stall={{
      estimate: stall.data?.stalled == null ? null : {
        suspected: stall.data.stalled, estimate: stall.data.stalled ? "UNKNOWN" : null, confidence: null, evidence: [],
      },
      loading: stall.loading, error: stall.error, onRefresh: stall.onRetry,
    }}
    events={{
      ...pickStatus(events), items, nextCursor: events.meta?.page?.next_cursor, hasPrev: cursor !== null,
      onFirst: () => setCursor(null), onNext: setCursor, errorsOnly,
      onErrorsOnlyChange: value => { setErrorsOnly(value); setCursor(null); },
      stepKey, onStepKeyChange: value => { setStepKey(value); setCursor(null); },
      pageSize, onPageSize: value => { setPageSize(value); setCursor(null); },
    }} />;
}

export function Schedules(actions: ActionProps) {
  const links = useOpsLinks();
  const { data, ...state } = useOpsResource<{ items: TransportSchedule[] }>("dagster/schedules");
  const items = data && schedules(data.items);
  return <>
    {data && items && items.length < data.items.length && <p role="status">일부 스케줄 상태를 확인할 수 없습니다.</p>}
    <ScheduleBoard {...state} {...refreshAfterAction(actions, state.onRetry)} items={items} links={links} listSources={dagster} />
  </>;
}

export function Failures({ liveUrl, liveEnabled, ...actions }: ActionProps & FailureLive) {
  const links = useOpsLinks();
  const [filters, setFilters] = useState<FailureInboxFilters>({});
  const [cursor, setCursor] = useState<string | null>(null);
  const [pageSize, setPageSize] = useState(25);
  const { data, meta, ...state } = useFailureResource<{ items: TransportFailure[] }>(
    failurePagePath(pageSize, cursor, filters.state), { liveUrl, liveEnabled });
  const items = data && visibleFailures(data.items, filters.include_canceled);
  // 커서는 서버 원본 쪽 기준이다. 표시할 행이 없어도 다음 쪽은 사용자가 직접 연다.
  const pageMeta = !filters.include_canceled && meta?.page
    ? { ...meta, page: { ...meta.page, total: null } } : meta;
  return <>
    {data && items && items.length < data.items.length && <p role="status" className="text-sm text-text-secondary">
      현재 페이지에서 수동 취소 {data.items.length - items.length}개를 제외했습니다.
      {meta?.page?.next_cursor && " 다음 페이지에 다른 실패가 있을 수 있습니다."}
    </p>}
    <FailureInbox
      className={data?.items.length && items?.length === 0 ? "[&_[data-slot=table-container]]:hidden" : undefined}
      {...state} meta={pageMeta} {...refreshAfterAction(actions, state.onRetry)} items={items && items.map(failure)} links={links}
      filters={filters} onFiltersChange={value => { setFilters(value); setCursor(null); }}
      hasPrev={cursor !== null} onFirst={() => setCursor(null)} onNext={setCursor}
      pageSize={pageSize} onPageSize={value => { setPageSize(value); setCursor(null); }} />
  </>;
}

export function Failure({ id, liveUrl, liveEnabled, ...actions }: ActionProps & FailureLive & { id: string }) {
  const links = useOpsLinks();
  const { data, ...state } = useFailureResource<{
    signature: TransportFailure; occurrences: { run_id: string; job_key: string; at: string }[];
  }>(`failures/${encodeURIComponent(id)}`, { liveUrl, liveEnabled }, id);
  return <FailureSignatureDetail {...state} {...refreshAfterAction(actions, state.onRetry)} data={data && failure(data.signature)} links={links}>
    {!!data?.occurrences.length && <section><h3>최근 발생</h3><ul>
      {data.occurrences.map(item => <li key={item.run_id}>{links.run
        ? <Link href={links.run(item.run_id)}>{item.job_key} · {item.run_id}</Link>
        : <span>{item.job_key} · {item.run_id}</span>}</li>)}
    </ul></section>}
  </FailureSignatureDetail>;
}

export function Datasets(actions: ActionProps) {
  const { data, ...state } = useOpsResource<{ items: TransportDataset[] }>("datasets");
  return <DatasetFreshness {...state} {...refreshAfterAction(actions, state.onRetry)} items={data && data.items.map(dataset)}
    links={{ dataset: () => "/ops/x/collections" }} />;
}
