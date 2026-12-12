import { notFound } from "next/navigation";

import { AddressRefresh } from "@/components/address-refresh";
import { PageHeader } from "@/components/admin-shell";
import { CollectionStatus } from "@/components/collection-status";

export default async function OpsExtension({ params }: { params: Promise<{ section: string }> }) {
  const { section } = await params;
  switch (section) {
    case "collections": return <><PageHeader title="교통 수집 상태" /><CollectionStatus /></>;
    case "address-refresh": return <><PageHeader title="주소 갱신" /><AddressRefresh /></>;
    default: notFound();
  }
}
