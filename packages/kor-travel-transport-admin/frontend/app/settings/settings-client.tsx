"use client";

import { AuthEventTable, SecretSettingsForm, SettingsSection, type AuthEventRow, type SecretFieldSpec } from "@kor-travel/ui/settings";
import { useOpsQuery } from "@kor-travel/ui/ops";
import { useState } from "react";

import { Button } from "@/components/ui/button";

/** `GET /v1/admin/settings`의 제공기관 키 한 줄(원문 없음). */
type ProviderKeySetting = {
  key: string;
  label: string;
  env_var: string;
  source: "db" | "env" | "none";
  status: { configured: boolean; hint: string | null };
  updated_at: string | null;
  updated_by: string | null;
};
type AuthEventPage = { items: AuthEventRow[]; next_before_id: number | null };
type Identity = { roles: { key: string }[] };

const SOURCE_LABEL = { db: "관리 화면에서 저장한 값", env: "환경 변수", none: "미설정" } as const;
const KST = new Intl.DateTimeFormat("ko-KR", { timeZone: "Asia/Seoul", dateStyle: "short", timeStyle: "short" });

function sourceText(item: ProviderKeySetting) {
  const base = `${item.env_var} · ${SOURCE_LABEL[item.source]}`;
  if (item.source !== "db" || !item.updated_at) return base;
  const at = new Date(item.updated_at);
  const when = Number.isNaN(at.getTime()) ? "" : ` · ${KST.format(at)}`;
  return `${base}${when}${item.updated_by ? ` · ${item.updated_by}` : ""}`;
}

async function readJson<T>(response: Response): Promise<T> {
  if (!response.ok) throw new Error(String(response.status));
  return (await response.json()) as T;
}

const PAGE = 50;
const MAX_EVENTS = 200; // API `limit` 상한

async function readJsonFrom<T>(url: string, signal: AbortSignal): Promise<T> {
  return readJson<T>(await fetch(url, { cache: "no-store", signal }));
}

/** 설정: 로그인 기록 · 제공기관 키 상태(읽기 전용) · 제공기관 키 변경(관리자). 공용 `@kor-travel/ui/settings` 구역을 쓴다. */
export function SettingsClient() {
  const [eventLimit, setEventLimit] = useState(PAGE);
  const [saved, setSaved] = useState<ProviderKeySetting[] | null>(null);
  const keysQuery = useOpsQuery(["admin-settings"],
    signal => readJsonFrom<{ provider_keys: ProviderKeySetting[] }>("/api/admin/settings", signal));
  const eventsQuery = useOpsQuery(["admin-auth-events", eventLimit],
    signal => readJsonFrom<AuthEventPage>(`/api/admin/auth-events?limit=${eventLimit}`, signal));
  const identityQuery = useOpsQuery(["admin-me"], signal => readJsonFrom<Identity>("/api/admin/me", signal));
  const keys = saved ?? keysQuery.data?.provider_keys ?? null;
  const events = eventsQuery.data?.items ?? null;
  const isAdmin = identityQuery.data?.roles.some(role => role.key === "admin") ?? false;

  const fields: SecretFieldSpec[] = (keys ?? []).map(item => ({
    key: item.key, label: item.label, description: sourceText(item), status: item.status,
  }));
  // 읽기 전용 목록은 설명을 그리지 않으므로 출처(env 이름·DB/env·마지막 변경)를 라벨 아래에 붙인다.
  const statusFields: SecretFieldSpec[] = (keys ?? []).map(item => ({
    key: item.key, status: item.status,
    label: <>{item.label}<span className="block text-xs font-normal text-muted-foreground">{sourceText(item)}</span></>,
  }));

  async function save(changed: Record<string, string>) {
    const response = await fetch("/api/admin/settings", {
      method: "PATCH", headers: { "content-type": "application/json" },
      body: JSON.stringify({ provider_keys: changed }),
    });
    const body = await readJson<{ provider_keys: ProviderKeySetting[] }>(response);
    setSaved(body.provider_keys);
  }

  return (
    <div className="grid gap-6" data-testid="transport-settings">
      <SettingsSection title="로그인 기록" description="관리 화면 로그인·로그아웃 결과입니다(최신순, KST).">
        <AuthEventTable rows={events} loading={eventsQuery.loading && events === null} error={eventsQuery.failed || undefined}
          onRetry={eventsQuery.retry} />
        {eventsQuery.data?.next_before_id && eventLimit < MAX_EVENTS ? (
          <div className="mt-3">
            <Button type="button" variant="outline" size="sm" onClick={() => setEventLimit(limit => Math.min(limit + PAGE, MAX_EVENTS))}>
              이전 기록 더 보기
            </Button>
          </div>
        ) : null}
      </SettingsSection>

      {keysQuery.failed && !saved ? (
        <SettingsSection title="제공기관 키" description="제공기관 키 상태를 불러오지 못했습니다.">
          <Button type="button" variant="outline" size="sm" onClick={keysQuery.retry}>다시 시도</Button>
        </SettingsSection>
      ) : (
        <>
          <SecretSettingsForm title="제공기관 키 상태"
            description="수집기와 API가 지금 쓰는 키의 설정 여부입니다. 관리 화면에서 저장한 값이 환경 변수보다 우선합니다."
            fields={statusFields} canEdit={false} readOnlyNotice="상태만 표시합니다. 원문은 표시하지 않습니다."
            onSave={async () => undefined} />
          <SecretSettingsForm title="제공기관 키 변경"
            description="새 키를 입력한 칸만 바꿉니다. 비워 두면 기존 값을 유지하며, 저장한 값은 재시작 없이 30초 안에 수집기·API에 반영됩니다."
            fields={fields} canEdit={isAdmin} readOnlyNotice="관리자만 변경할 수 있습니다." onSave={save} />
        </>
      )}
    </div>
  );
}
