// SPDX-License-Identifier: GPL-3.0-or-later
"use client";

import { hasAdminRole } from "@kor-travel/ui/admin-identity";
import type { SettingsState } from "@kor-travel/ui/settings";
import { useLayoutEffect, useRef, useState } from "react";

import { useAdminIdentity } from "@/components/admin-identity-query";
import { onAdminLogout } from "@/lib/admin-logout";

// 세션 폐기는 경로 전환과 별개로 처리한다. 이전 화면의 지연된 동작도 막는다.
export function useSettingsSession() {
  const identity = useAdminIdentity();
  const { roles, actor } = identity;
  const [expired, setExpired] = useState(false);
  const failed = identity.query.failed;
  const state: SettingsState = expired ? "denied" : failed ? "error"
    : identity.query.loading ? "loading" : actor?.trim() ? "ready" : "denied";
  const sessionKey = state === "ready" ? JSON.stringify([actor, roles.status, roles.roles]) : null;
  const current = useRef<string | null>(null);
  useLayoutEffect(() => {
    current.current = sessionKey;
    const unsubscribe = onAdminLogout(() => {
      current.current = null;
      setExpired(true);
    });
    return () => {
      current.current = null;
      unsubscribe();
    };
  }, [sessionKey]);
  return {
    identity, sessionKey, state, retry: identity.query.retry,
    isAdmin: sessionKey !== null && hasAdminRole(roles, "admin"),
    isCurrent: () => sessionKey !== null && current.current === sessionKey,
  };
}
