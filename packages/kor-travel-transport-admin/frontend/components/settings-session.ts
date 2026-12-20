// SPDX-License-Identifier: GPL-3.0-or-later
"use client";

import { hasAdminRole } from "@kor-travel/ui/admin-identity";
import type { SettingsState } from "@kor-travel/ui/settings";
import { type SyntheticEvent, useEffectEvent, useLayoutEffect, useMemo, useRef, useState } from "react";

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
  // 같은 계정으로 돌아와도 이전 화면의 콜백은 다시 유효해지지 않는다.
  const generation = useMemo(() => ({ sessionKey }), [sessionKey]);
  const current = useRef<typeof generation | null>(null);
  const recheck = useEffectEvent(() => {
    if (expired) return;
    // 렌더링을 기다리지 않고 이전 콜백부터 막는다. 재조회 중에는 경계가 폼을 닫는다.
    current.current = null;
    identity.query.retry();
  });
  useLayoutEffect(() => {
    current.current = generation;
    const focus = () => recheck();
    const restore = (event: PageTransitionEvent) => { if (event.persisted) recheck(); };
    window.addEventListener("focus", focus);
    window.addEventListener("pageshow", restore);
    const unsubscribe = onAdminLogout(() => {
      current.current = null;
      setExpired(true);
    });
    return () => {
      current.current = null;
      window.removeEventListener("focus", focus);
      window.removeEventListener("pageshow", restore);
      unsubscribe();
    };
  }, [generation]);
  const isCurrent = () => sessionKey !== null && current.current === generation;
  // 공용 비밀번호 폼은 제출 즉시 전송한다. 이전 폼이 사라지기 전에도 제출을 차단한다.
  function guardPasswordSubmit(event: SyntheticEvent) {
    if (isCurrent()) return;
    event.preventDefault();
    event.stopPropagation();
  }
  return {
    identity, sessionKey, state, retry: identity.query.retry,
    isAdmin: sessionKey !== null && hasAdminRole(roles, "admin"),
    isCurrent, guardPasswordSubmit,
  };
}
