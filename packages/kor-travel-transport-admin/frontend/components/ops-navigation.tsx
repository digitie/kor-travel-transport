"use client";

import { AppMenu, type AppMenuLinkProps } from "@kor-travel/ui/app-menu";
import {
  OPS_NAV_ITEMS, opsMenuGroups, type OpsCapabilities,
} from "@kor-travel/ui/ops";
import {
  BellIcon, CalendarClockIcon, ChartNoAxesCombinedIcon, HeartPulseIcon, LayoutDashboardIcon, ListTreeIcon,
  ListChecksIcon, MapPinIcon, NetworkIcon, WorkflowIcon,
} from "lucide-react";
import Link from "next/link";
import { createContext, useContext, useMemo, type ReactNode } from "react";

import { opsHref } from "@/lib/ops-console-client";
import { OPS_EXTENSIONS } from "./admin-nav";
import { useOpsResource } from "./ops-console-resource";
import { opsQuery } from "./ops-menu";
import { PageHeader } from "./page-header";

type CapabilityState = ReturnType<typeof useOpsResource<OpsCapabilities>> & { scope: string | null };
const Capabilities = createContext<CapabilityState | null>(null);

export function OpsMenuProvider({ children, scope }: { children: ReactNode; scope: string | null }) {
  const { data, error, loading, meta, onRetry } = useOpsResource<OpsCapabilities>(scope ? "capabilities" : null, scope);
  const state = useMemo(() => ({ data, error, loading, meta, onRetry, scope }), [data, error, loading, meta, onRetry, scope]);
  return <Capabilities.Provider value={state}>{children}</Capabilities.Provider>;
}

export function useOpsCapabilities(view: string, id: string) {
  const shared = useContext(Capabilities);
  const standalone = useOpsResource<OpsCapabilities>(shared ? null : "capabilities");
  if (!shared) return standalone;
  // 쿼리가 바뀌면 셸과 서버 본문이 서로 다른 렌더에서 도착할 수 있다.
  const target = opsQuery(shared.scope?.split("?")[1]);
  const current = target.view === view && target.id === id;
  return current ? shared : { ...shared, data: null, loading: true, error: null };
}

const routes = Object.fromEntries(OPS_NAV_ITEMS.map(({ view }) => [view, view === "overview" ? "/ops" : opsHref(view)]));
const icons = {
  overview: <LayoutDashboardIcon aria-hidden="true" className="size-4" />,
  dagster: <WorkflowIcon aria-hidden="true" className="size-4" />,
  failures: <BellIcon aria-hidden="true" className="size-4" />,
  schedules: <CalendarClockIcon aria-hidden="true" className="size-4" />,
  datasets: <HeartPulseIcon aria-hidden="true" className="size-4" />,
  resources: <ChartNoAxesCombinedIcon aria-hidden="true" className="size-4" />,
  calls: <NetworkIcon aria-hidden="true" className="size-4" />,
  logs: <ListTreeIcon aria-hidden="true" className="size-4" />,
};
const extensions = Object.entries(OPS_EXTENSIONS).map(([id, { href, title }]) => ({
  id, href, label: title, icon: id === "collections" ? <ListChecksIcon aria-hidden="true" className="size-4" /> : <MapPinIcon aria-hidden="true" className="size-4" />,
}));

export function useOpsAccess() {
  const capabilities = useContext(Capabilities)?.data?.capabilities ?? [];
  return { canDagster: capabilities.includes("dagster"), canFailures: capabilities.includes("failures") };
}

export function useOpsGroups() {
  const state = useContext(Capabilities);
  const groups = opsMenuGroups({ capabilities: state?.data?.capabilities ?? [], routes, extensions, icons });
  if (state?.error) {
    groups.unshift({ id: "menu-recovery", label: "운영 메뉴 조회 실패", items: [
      { id: "retry-capabilities", label: "운영 메뉴 다시 시도", onSelect: state.onRetry },
    ] });
  }
  return groups;
}

export function AdminMenuLink(props: AppMenuLinkProps) {
  return <Link {...props} />;
}

export function HomeOpsMenu() {
  const groups = useOpsGroups();
  return <AppMenu selection="solid" orientation="vertical" groups={groups} label="운영 바로가기" linkComponent={AdminMenuLink} />;
}

export function OpsExtensionHeader({ section }: { section: keyof typeof OPS_EXTENSIONS }) {
  const { title, description } = OPS_EXTENSIONS[section];
  return <PageHeader title={title} description={description} />;
}
