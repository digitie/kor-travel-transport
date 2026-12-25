import type { Metadata } from "next";

import { FeesView } from "@/components/pages/fees-view";

export const metadata: Metadata = { title: "요금계산" };

export const dynamic = "force-dynamic";
export const revalidate = 0;
export const fetchCache = "force-no-store";

export default function Page() {
  return <FeesView />;
}
