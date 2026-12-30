// SPDX-License-Identifier: GPL-3.0-or-later
import type { Metadata } from "next";

import { PAGE_HEADINGS } from "@/components/admin-nav";
import { PageHeader } from "@/components/admin-shell";
import { TransportKeys } from "./transport-keys";

export const metadata: Metadata = { title: "외부 API 키" };

export default function ApiKeysPage() {
  return (
    <>
      <PageHeader {...PAGE_HEADINGS["/settings/api-keys"]} />
      <TransportKeys />
    </>
  );
}
