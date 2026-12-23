// SPDX-License-Identifier: GPL-3.0-or-later
"use client";

import { useAdminSettingsSession } from "@kor-travel/ui/settings";

import { useAdminIdentity } from "@/components/admin-identity-query";
import { onAdminLogout } from "@/lib/admin-logout";

/** 설정 화면의 세션 상태. 세션 폐기는 화면 이동과 별개로 처리해 이전 화면의 늦은 동작도 막는다. */
export function useSettingsSession() {
  const identity = useAdminIdentity();
  const { loading, failed, retry } = identity.query;
  return {
    identity,
    ...useAdminSettingsSession({ actor: identity.actor, roles: identity.roles, loading, failed, refetch: retry, subscribe: onAdminLogout }),
  };
}
