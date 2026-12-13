"use client";

import { OpsNavigation, type OpsCapabilities, type OpsNavExtension } from "@kor-travel/ui/ops";
import Link from "next/link";

import { opsHref } from "@/lib/ops-console-client";
import { OPS_EXTENSIONS } from "./admin-nav";
import { useOpsResource } from "./ops-console-resource";
import { PageHeader } from "./page-header";

export const REQUEST_LABEL = "요청 추적";

export function TransportOpsNavigation({ capabilities, active }: { capabilities: readonly string[]; active: string }) {
  const extensions: OpsNavExtension[] = Object.values(OPS_EXTENSIONS).map(({ href, title }) => ({
    href, label: title, active: active === href,
  }));
  if (capabilities.includes("logs")) {
    extensions.unshift({ href: opsHref("request"), label: REQUEST_LABEL, active: active === "request" });
  }
  return <OpsNavigation capabilities={capabilities} hrefFor={view => opsHref(view)} active={active}
    extensions={extensions} linkComponent={Link} />;
}

export function OpsExtensionHeader({ section }: { section: keyof typeof OPS_EXTENSIONS }) {
  const { data } = useOpsResource<OpsCapabilities>("capabilities");
  const { href, title, description } = OPS_EXTENSIONS[section];
  return <>
    <PageHeader title={title} description={description} />
    <TransportOpsNavigation capabilities={data?.capabilities ?? []} active={href} />
  </>;
}
