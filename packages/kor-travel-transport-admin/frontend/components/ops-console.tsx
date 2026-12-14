"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import {
  createOpsActionStateStore, OPS_NAV_ITEMS, opsNavLabel, OpsScreenFallback, ResourceBoard,
  type OpsActionHandlers, type OpsResources,
} from "@kor-travel/ui/ops";

import { onAdminLogout } from "@/lib/admin-logout";
import { checkOpsAction, opsHref, submitOpsAction } from "@/lib/ops-console-client";
import { PAGE_HEADINGS } from "./admin-nav";
import { PageHeader } from "./admin-shell";
import { Call, Calls, Logs, Requests } from "./ops-console-explorers";
import { Overview } from "./ops-dashboard";
import { ActionRecovery } from "./ops-console-recovery";
import { Catalog, Datasets, Failure, Failures, Job, Run, Schedules, type ActionProps } from "./ops-console-pipeline";
import { detailLinks, detailParent, OpsLinks } from "./ops-menu";
import { useOpsCapabilities } from "./ops-navigation";
import { useOpsResource } from "./ops-console-resource";
import { Button } from "./ui/button";

function resolveScreen(view: string, id: string, capabilities: readonly string[]) {
  const parent = detailParent.get(view);
  const item = OPS_NAV_ITEMS.find(entry => entry.view === (parent ?? view));
  if (!item) return { available: false, title: PAGE_HEADINGS["/ops"].title };
  return {
    available: capabilities.includes(item.capability) && (!parent || view === "request" || !!id),
    title: opsNavLabel(item.view),
  };
}

export function OpsConsole({ view, id, liveUrl }: { view: string; id: string; liveUrl: string | null }) {
  const capabilities = useOpsCapabilities(view, id);
  const [actionStore] = useState(createOpsActionStateStore);
  const [unknown, setUnknown] = useState<string | null>(null);
  const actions: OpsActionHandlers = {
    run: submitOpsAction,
    checkStatus: checkOpsAction,
    onResult: (response, intent) => {
      if (response.result === "unknown" && response.reason_code !== "IDEMPOTENCY_IN_PROGRESS") setUnknown(intent.actionId);
      else setUnknown(current => current === intent.actionId ? null : current);
      if (response.result === "accepted" || response.result === "unchanged") capabilities.onRetry();
    },
  };
  const advertised = capabilities.data?.capabilities ?? [];
  const { available, title } = resolveScreen(view, id, advertised);
  const props = { actions, actionStore };
  // 같은 주소에서도 권한을 다시 확인하면 이전 계정의 선택·검색·실시간 구독을 폐기한다.
  const logScreen = view === "logs" || view === "request";
  const refreshAccess = capabilities.onRetry;
  const [suspended, suspend] = useState(false);
  useEffect(() => {
    if (!logScreen) return;
    // 탭을 떠나면 상세와 구독을 먼저 폐기한다. 같은 권한으로 다시 로그인해도 새로 조회한다.
    function discard() { suspend(true); }
    function resume() {
      if (document.hidden) return;
      refreshAccess();
      suspend(false);
    }
    function visibility() {
      if (document.hidden) discard();
      else resume();
    }
    function restore(event: PageTransitionEvent) {
      if (event.persisted) resume();
    }
    const unsubscribe = onAdminLogout(discard);
    document.addEventListener("visibilitychange", visibility);
    window.addEventListener("focus", resume);
    window.addEventListener("pagehide", discard);
    window.addEventListener("pageshow", restore);
    return () => {
      unsubscribe();
      document.removeEventListener("visibilitychange", visibility);
      window.removeEventListener("focus", resume);
      window.removeEventListener("pagehide", discard);
      window.removeEventListener("pageshow", restore);
    };
  }, [logScreen, refreshAccess]);
  const panelKey = logScreen ? JSON.stringify([view, id, capabilities.meta?.request_id, advertised]) : undefined;
  const topics = advertised.includes("live") ? capabilities.data?.topics ?? [] : [];

  return <>
    <PageHeader {...PAGE_HEADINGS["/ops"]} title={title} />
    {unknown && advertised.includes("overview") && view !== "action" && <p role="status" className="mb-4">
      동작 결과 확인 필요 · <Link className="underline" href={opsHref("action", unknown)}>동작 복구</Link>
    </p>}
    <div className="min-w-0 space-y-4">{logScreen && suspended
      ? <p role="status">로그 조회를 중단했습니다. <Button variant="outline" onClick={() => {
        refreshAccess();
        suspend(false);
      }}>권한 다시 확인</Button></p>
      : capabilities.data && !(logScreen && (capabilities.loading || capabilities.error))
      ? <ConsolePanel key={panelKey} view={view} id={id} available={available} advertised={advertised} actionProps={props} liveUrl={liveUrl} topics={topics} />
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

function ConsolePanel({ view, id, available, advertised, actionProps, liveUrl, topics }: {
  view: string; id: string; available: boolean; advertised: readonly string[]; actionProps: ActionProps; liveUrl: string | null; topics: string[];
}) {
  if (!available) return <p role="status">이 운영 화면을 사용할 수 없습니다.</p>;
  const failureLive = { liveUrl, liveEnabled: topics.includes("failure.signature") };
  const screens = {
    overview: <Overview capabilities={advertised} />, dagster: <Catalog />, schedules: <Schedules {...actionProps} />,
    failures: <Failures {...actionProps} {...failureLive} />, datasets: <Datasets {...actionProps} />,
    resources: <Resources />, calls: <Calls />,
    job: <Job key={id} id={id} {...actionProps} />, run: <Run key={id} id={id} {...actionProps} />,
    failure: <Failure key={id} id={id} {...failureLive} {...actionProps} />, call: <Call id={id} />,
    logs: <Logs key={id} id={id} liveUrl={liveUrl} liveEnabled={topics.includes("log.tail")} />, request: <Requests id={id} />,
    action: <ActionRecovery key={id} id={id} />,
  };
  return <OpsLinks.Provider value={detailLinks(advertised)}>{screens[view as keyof typeof screens]}</OpsLinks.Provider>;
}
