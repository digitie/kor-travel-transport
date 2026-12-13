"use client";

import Link from "next/link";
import { useState } from "react";
import {
  createOpsActionStateStore, OPS_NAV_ITEMS, opsNavLabel, OpsScreenFallback, ResourceBoard,
  type OpsCapabilities, type OpsActionHandlers, type OpsNavView, type OpsResources,
} from "@kor-travel/ui/ops";

import { checkOpsAction, opsHref, submitOpsAction } from "@/lib/ops-console-client";
import { PAGE_HEADINGS } from "./admin-nav";
import { PageHeader } from "./admin-shell";
import { Call, Calls, Logs, Requests } from "./ops-console-explorers";
import { ActionRecovery } from "./ops-console-recovery";
import { Catalog, Datasets, Failure, Failures, Job, Overview, Run, Schedules, type ActionProps } from "./ops-console-pipeline";
import { REQUEST_LABEL, TransportOpsNavigation } from "./ops-navigation";
import { useOpsResource } from "./ops-console-resource";
import { Button } from "./ui/button";

const detailParent = new Map<string, OpsNavView>([
  ["job", "dagster"], ["run", "dagster"], ["failure", "failures"], ["call", "calls"], ["action", "overview"],
]);

function resolveScreen(view: string, id: string, capabilities: readonly string[]) {
  if (view === "request" && capabilities.includes("logs")) {
    return { active: view, available: true, title: REQUEST_LABEL };
  }
  const parent = detailParent.get(view);
  const item = OPS_NAV_ITEMS.find(entry => entry.view === (parent ?? view));
  if (!item) return { active: "", available: false, title: PAGE_HEADINGS["/ops"].title };
  return {
    active: item.view,
    available: capabilities.includes(item.capability) && (!parent || !!id),
    title: opsNavLabel(item.view),
  };
}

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
  const advertised = capabilities.data?.capabilities ?? [];
  const { active, available, title } = resolveScreen(view, id, advertised);
  const props = { actions, actionStore };
  const topics = capabilities.data?.topics ?? [];

  return <>
    <PageHeader {...PAGE_HEADINGS["/ops"]} title={title} />
    <TransportOpsNavigation capabilities={advertised} active={active} />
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
