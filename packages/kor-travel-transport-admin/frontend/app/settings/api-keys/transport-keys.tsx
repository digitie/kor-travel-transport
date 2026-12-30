// SPDX-License-Identifier: GPL-3.0-or-later
"use client";

import { ExternalKeysScreen, type ExternalKey, type ExternalKeyIssued, type ExternalKeyUsage } from "@kor-travel/ui/public-api-keys";
import { SettingsBoundary, useSettingsQuery } from "@kor-travel/ui/settings";

import { useSettingsSession } from "@/components/settings-session";

async function send<T>(suffix: string, method = "GET", data?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`/api/admin/api-keys${suffix}`, {
    method, signal, cache: "no-store", redirect: "error",
    ...(data === undefined ? {} : { body: JSON.stringify(data), headers: { "content-type": "application/json" } }),
  });
  if (!response.ok) {
    if (response.status === 422) throw new Error("허용 사이트, 만료일과 호출 한도를 확인해 주세요.");
    if (response.status === 401 || response.status === 403) throw new Error("관리자 로그인을 확인해 주세요.");
    throw new Error("외부 API 키 요청을 처리하지 못했습니다. 목록을 다시 확인해 주세요.");
  }
  return response.json() as Promise<T>;
}

export function TransportKeys() {
  const access = useSettingsSession();
  const { sessionKey, isAdmin } = access;
  const query = useSettingsQuery({
    sessionKey, enabled: isAdmin, queryKey: "transport-external-keys",
    read: signal => send<ExternalKey[]>("", "GET", undefined, signal),
  });
  async function write<T>(suffix: string, method: string, data?: unknown) {
    if (!access.isCurrent() || !isAdmin) throw new Error("관리자 로그인을 확인해 주세요.");
    const result = await send<T>(suffix, method, data);
    if (!access.isCurrent()) throw new Error("세션이 만료되었습니다.");
    return result;
  }
  return (
    <SettingsBoundary sessionKey={sessionKey} state={access.state} deniedMessage="관리자만 외부 API 키를 관리할 수 있습니다.">
      {sessionKey && isAdmin ? (
        <ExternalKeysScreen key={sessionKey} keys={query.data} loading={query.loading} canEdit
          places={["server", "browser"]}
          error={query.failed ? "외부 API 키를 읽지 못했습니다." : null} onRetry={query.retry}
          onIssue={body => write<ExternalKeyIssued>("", "POST", body)}
          onChange={(id, body) => write(`/${encodeURIComponent(id)}`, "PATCH", body)}
          onRevoke={id => write(`/${encodeURIComponent(id)}`, "DELETE")}
          loadUsage={(id, signal) => send<ExternalKeyUsage[]>(`/${encodeURIComponent(id)}/usage`, "GET", undefined, signal)}
          onRefresh={query.refresh}
        />
      ) : <p>관리자만 외부 API 키를 관리할 수 있습니다.</p>}
    </SettingsBoundary>
  );
}
