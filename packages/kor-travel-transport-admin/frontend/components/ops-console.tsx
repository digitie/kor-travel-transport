"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import {
  createOpsActionStateStore, OPS_NAV_ITEMS, opsNavLabel, OpsScreenFallback, OpsSessionBoundary, OpsResourceScreen,
  type OpsActionHandlers, type OpsCapabilities, type OpsResources,
} from "@kor-travel/ui/ops";

import { onAdminLogout } from "@/lib/admin-logout";
import { checkOpsAction, opsHref, readOps, submitOpsAction } from "@/lib/ops-console-client";
import { PAGE_HEADINGS } from "./admin-nav";
import { PageHeader } from "./admin-shell";
import { Call, Calls, Logs, Requests } from "./ops-console-explorers";
import { Overview } from "./ops-dashboard";
import { ActionRecovery } from "./ops-console-recovery";
import { Catalog, Datasets, Failure, Failures, Job, Run, Schedules, type ActionProps } from "./ops-console-pipeline";
import { detailLinks, detailParent, OpsLinks } from "./ops-menu";
import { useOpsCapabilities } from "./ops-navigation";
import { Button } from "./ui/button";

function resolveScreen(view: string, id: string, capabilities: readonly string[]) {
  const parent = detailParent.get(view);
  const item = OPS_NAV_ITEMS.find(entry => entry.view === (parent ?? view));
  if (!item) return { available: false, title: PAGE_HEADINGS["/ops"].title };
  return {
    available: capabilities.includes(item.capability) && (view !== "call" || capabilities.includes("logs")) &&
      (!parent || view === "request" || !!id),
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
  const protectedView = ["logs", "request", "calls", "call", "resources"].includes(view);
  const access = capabilities.data;
  const refreshAccess = capabilities.onRetry;
  const verify = useMemo(() => explorerVerifier(access, refreshAccess), [access, refreshAccess]);
  const topics = advertised.includes("live") ? access?.topics ?? [] : [];
  const panel = <ConsolePanel view={view} id={id} available={available} advertised={advertised}
    actionProps={props} liveUrl={liveUrl} topics={topics} />;

  return <>
    <PageHeader {...PAGE_HEADINGS["/ops"]} title={title} />
    {unknown && advertised.includes("overview") && view !== "action" && <p role="status" className="mb-4">
      동작 결과 확인 필요 · <Link className="underline" href={opsHref("action", unknown)}>동작 복구</Link>
    </p>}
    <div className="min-w-0 space-y-4">
      {!access || (protectedView && (capabilities.loading || capabilities.error))
        ? <OpsScreenFallback {...capabilities} slot="transport-ops" />
        : protectedView && available
          ? <OpsSessionBoundary scopeKey={JSON.stringify([view, id, advertised])} verify={verify} subscribe={onAdminLogout}>
            {panel}
          </OpsSessionBoundary>
          : panel}
    </div>
  </>;
}

// 첫 조회는 셸과 본문이 공유한다. 복귀 시에는 BFF에서 새로 확인하고 메뉴 권한이 바뀌면 함께 다시 읽는다.
function explorerVerifier(access: OpsCapabilities | null, refreshAccess: () => void) {
  let initial = true;
  const scope = (data: OpsCapabilities) => JSON.stringify([data.capabilities, data.topics]);
  return async (signal: AbortSignal) => {
    if (!access) return null;
    if (initial) {
      initial = false;
      return scope(access);
    }
    try {
      const { data, meta } = await readOps<OpsCapabilities>("capabilities", signal);
      if (signal.aborted) return null;
      // 단일 관리자 역할에서도 다른 로그인일 수 있어 새 조회 ID로 이전 선택·구독을 폐기한다.
      if (scope(data) === scope(access)) return meta.request_id;
    } catch {
      if (signal.aborted) return null;
    }
    refreshAccess();
    return null;
  };
}

function Resources() {
  return <OpsResourceScreen
    loadResources={signal => readOps<OpsResources>("resources", signal)}
    intervalMs={false}
    errorMessage={error => error instanceof Error && "status" in error ? error.message : null}
    renderRefresh={(refresh, loading) => <div className="flex justify-end">
      <Button type="button" variant="outline" size="sm" loading={loading} onClick={refresh}>
        자원 새로고침
      </Button>
    </div>}
  />;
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
