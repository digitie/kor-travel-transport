import type { Metadata } from "next";

import { HistoryView } from "@/components/pages/history-view";

export const metadata: Metadata = { title: "과거조회" };

export const dynamic = "force-dynamic";
export const revalidate = 0;
export const fetchCache = "force-no-store";

export default function Page() {
  return <HistoryView />;
}
