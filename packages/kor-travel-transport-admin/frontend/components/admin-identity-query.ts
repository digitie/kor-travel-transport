"use client";

import type { AdminIdentityRole } from "@kor-travel/ui/admin-identity";
import { useOpsQuery } from "@kor-travel/ui/ops";

export type AdminIdentityValue = { actor: string; roles: AdminIdentityRole[] };

async function readIdentity(signal: AbortSignal): Promise<AdminIdentityValue | null> {
  const response = await fetch("/api/admin/me", { cache: "no-store", signal });
  if (!response.ok) return null;
  const value = (await response.json()) as AdminIdentityValue;
  return Array.isArray(value?.roles) ? value : null;
}

/** rail 하단 계정·권한(common AC-6) — `GET /api/admin/me`. 조회 실패면 null(표시하지 않는다). */
export function useAdminIdentity(enabled: boolean) {
  return useOpsQuery(["admin-me"], readIdentity, { enabled }).data ?? null;
}
