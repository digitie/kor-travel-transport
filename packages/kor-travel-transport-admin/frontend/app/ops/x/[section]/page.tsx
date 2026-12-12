import { notFound } from "next/navigation";

import { AddressRefresh } from "@/components/address-refresh";
import { PAGE_HEADINGS } from "@/components/admin-nav";
import { PageHeader } from "@/components/admin-shell";
import { CollectionStatus } from "@/components/collection-status";

export default async function OpsExtension({ params }: { params: Promise<{ section: string }> }) {
  const { section } = await params;
  switch (section) {
    case "collections": return <><PageHeader title="교통 수집 상태" /><CollectionStatus /></>;
    case "address-refresh": return <><PageHeader {...PAGE_HEADINGS["/ops/x/address-refresh"]} /><AddressRefresh /></>;
    default: notFound();
  }
}
