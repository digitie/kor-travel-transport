"use client";

import Link from "next/link";
import { useState } from "react";
import {
  createOpsActionStateStore, OpsScreenFallback, ResourceBoard,
  type OpsCapabilities, type OpsActionHandlers, type OpsResources,
} from "@kor-travel/ui/ops";

import { checkOpsAction, opsHref, submitOpsAction } from "@/lib/ops-console-client";
import { PAGE_HEADINGS } from "./admin-nav";
import { PageHeader } from "./admin-shell";
import { Call, Calls, Logs, Requests } from "./ops-console-explorers";
import { ActionRecovery } from "./ops-console-recovery";
import { Catalog, Datasets, Failure, Failures, Job, Overview, Run, Schedules, type ActionProps } from "./ops-console-pipeline";
import { useOpsResource } from "./ops-console-resource";
import { Button } from "./ui/button";

const views = [
  { view: "overview", label: "개요", capability: "overview" },
  { view: "dagster", label: "파이프라인", capability: "dagster" },
  { view: "schedules", label: "스케줄", capability: "dagster" },
  { view: "failures", label: "실패 서명", capability: "failures" },
  { view: "datasets", label: "데이터 신선도", capability: "datasets" },
  { view: "resources", label: "자원", capability: "resources" },
  { view: "calls", label: "API 호출", capability: "calls" },
  { view: "logs", label: "로그", capability: "logs" },
  { view: "request", label: "요청 추적", capability: "logs" },
] as const;
const detailParent = new Map([["job", "dagster"], ["run", "dagster"], ["failure", "failures"], ["call", "calls"], ["action", "overview"]]);

export function OpsConsole({ view, id, liveUrl }: { view: string; id: string; liveUrl: string | null }) {
  const capabilities = useOpsResource<OpsCapabilities>("capabilities");
  const [actionStore] = useState(createOpsActionStateStore);
  const [unknown, setUnknown] = useState<string | null>(null);
  const actions: OpsActionHandlers = {
    run: submitOpsAction,
    checkStatus: checkOpsAction,
    onResult: (response, intent) => {
      if (response.result === "unknown") setUnknown(intent.actionId);
      else setUnknown(current => current === intent.actionId ? null : current);
      if (response.result === "accepted" || response.result === "unchanged") capabilities.onRetry();
    },
  };
  const active = detailParent.get(view) ?? view;
  const enabled = new Set(capabilities.data?.capabilities);
  const shown = views.filter(item => enabled.has(item.capability));
  const props = { actions, actionStore };
  const topics = capabilities.data?.topics ?? [];

  const available = shown.some(item => item.view === active) && (!detailParent.has(view) || !!id);

  return <>
    <PageHeader {...PAGE_HEADINGS["/ops"]} />
    <nav aria-label="운영 콘솔 화면" className="mb-4 flex flex-wrap gap-1 border-b border-border pb-2">
      {shown.map(item => <Link key={item.view} href={opsHref(item.view)}
        aria-current={active === item.view ? "page" : undefined}
        className="rounded-control px-3 py-2 text-sm hover:bg-surface-subtle aria-[current=page]:bg-surface-subtle aria-[current=page]:font-semibold">
        {item.label}
      </Link>)}
      <Link href="/ops/x/collections" className="rounded-control px-3 py-2 text-sm hover:bg-surface-subtle">교통 수집 상태</Link>
      <Link href="/ops/x/address-refresh" className="rounded-control px-3 py-2 text-sm hover:bg-surface-subtle">주소 갱신</Link>
    </nav>
    {unknown && view !== "action" && <p role="status" className="mb-4">
      동작 결과 확인 필요 · <Link className="underline" href={opsHref("action", unknown)}>동작 복구</Link>
    </p>}
    <div className="min-w-0 space-y-4">{capabilities.data
      ? <ConsolePanel view={view} id={id} available={available} actionProps={props} liveUrl={liveUrl} topics={topics} />
      : <OpsScreenFallback {...capabilities} slot="transport-ops" />}</div>
  </>;
}

function Resources() {
  const snapshot = useOpsResource<OpsResources>("resources");
  return <>
    {snapshot.data && !snapshot.error && <div className="flex justify-end">
      <Button type="button" variant="outline" size="sm" loading={snapshot.loading} onClick={snapshot.onRetry}>
        자원 새로고침
      </Button>
    </div>}
    <ResourceBoard {...snapshot} />
  </>;
}

function ConsolePanel({ view, id, available, actionProps, liveUrl, topics }: {
  view: string; id: string; available: boolean; actionProps: ActionProps; liveUrl: string | null; topics: string[];
}) {
  if (!available) return <p role="status">이 운영 화면을 사용할 수 없습니다.</p>;
  const failureLive = { liveUrl, liveEnabled: topics.includes("failure.signature") };
  const screens = {
    overview: <Overview />, dagster: <Catalog />, schedules: <Schedules {...actionProps} />,
    failures: <Failures {...actionProps} {...failureLive} />, datasets: <Datasets {...actionProps} />,
    resources: <Resources />, calls: <Calls />,
    job: <Job key={id} id={id} {...actionProps} />, run: <Run key={id} id={id} {...actionProps} />,
    failure: <Failure key={id} id={id} {...failureLive} {...actionProps} />, call: <Call id={id} />,
    logs: <Logs key={id} id={id} liveUrl={liveUrl} liveEnabled={topics.includes("log.tail")} />, request: <Requests id={id} />,
    action: <ActionRecovery key={id} id={id} />,
  };
  return screens[view as keyof typeof screens];
}
