"use client";

import { hasAdminRole } from "@kor-travel/ui/admin-identity";
import { useSettingsSession } from "@/components/settings-session";
import {
  AuthEventSection, SettingsBoundary, useSettingsQuery, SecretSettingsForm, AdminPasswordSection, SettingsWorkspace, SettingsSection, type AuthEventRow, type SecretFieldSpec, type SecretStatus,
} from "@kor-travel/ui/settings";
import { useState } from "react";

import { type AdminIdentityState } from "@/components/admin-identity-query";
import { Button } from "@/components/ui/button";

/** `GET /v1/admin/settings`의 provider 키 한 줄(원문 없음). */
type ProviderKeySetting = {
  key: string;
  label: string;
  env_var: string;
  source: "db" | "env" | "none";
  /** 공용 상태. `error`(저장값을 읽을 수 없음)면 공용 설정 구역이 "읽을 수 없음"·사유를 보이고 저장에서 뺀다. */
  status: SecretStatus;
  updated_at: string | null;
  updated_by: string | null;
};
type AuthEventPage = { items: AuthEventRow[]; next_before_id: number | null };
/** `GET·PATCH /v1/admin/settings` 응답. `writable=false`면 암호화 key가 없어 DB 키 저장이 꺼져 있다. */
type SettingsResponse = { provider_keys: ProviderKeySetting[]; writable: boolean };
const WRITES_CLOSED_NOTICE = "암호화 key(TRANSPORT_CREDENTIAL_ENCRYPTION_KEY)가 설정되지 않아 제공기관 키를 저장할 수 없습니다. 저장된 값이 없는 키는 환경 변수 값을 쓰고, 저장된 값은 읽지 못해 비어 있습니다.";

const SOURCE_LABEL = { db: "관리 화면에서 저장한 값", env: "환경 변수", none: "미설정" } as const;
/** 로그인 기록 사유 코드의 화면 문구(API·BFF가 남기는 코드). */
const REASON_LABEL: Record<string, string> = {
  invalid_credentials: "아이디 또는 비밀번호 불일치",
  rate_limited: "시도 횟수 초과",
  not_configured: "로그인 설정 없음",
};
const KST = new Intl.DateTimeFormat("ko-KR", { timeZone: "Asia/Seoul", dateStyle: "short", timeStyle: "short" });
const PAGE = 50;

class HttpError extends Error {
  constructor(readonly status: number) { super(String(status)); }
}

function sourceText(item: ProviderKeySetting) {
  const base = `${item.env_var} · ${SOURCE_LABEL[item.source]}`;
  if (item.source !== "db" || !item.updated_at) return base;
  const at = new Date(item.updated_at);
  const when = Number.isNaN(at.getTime()) ? "" : ` · ${KST.format(at)}`;
  return `${base}${when}${item.updated_by ? ` · ${item.updated_by}` : ""}`;
}

async function readJson<T>(response: Response): Promise<T> {
  if (!response.ok) throw new HttpError(response.status);
  return (await response.json()) as T;
}

async function readJsonFrom<T>(url: string, signal?: AbortSignal): Promise<T> {
  return readJson<T>(await fetch(url, { cache: "no-store", signal }));
}

const withReasonLabels = (rows: readonly AuthEventRow[]) =>
  rows.map(row => ({ ...row, reason: row.reason ? REASON_LABEL[row.reason] ?? row.reason : row.reason }));

/** 역할 설정 오류(403)는 일반 실패와 구분해 알린다. */
function failureMessage(error: unknown, what: string) {
  const status = error instanceof Error ? (error as { status?: unknown }).status : undefined;
  return status === 403
    ? `${what}을(를) 볼 수 있는 관리 역할이 없습니다. 관리 화면 역할 설정(TRANSPORT_ADMIN_SESSION_ROLES)을 확인하세요.`
    : `${what}을(를) 불러오지 못했습니다.`;
}

function FailureNotice({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div role="alert" className="grid justify-items-start gap-2 text-sm">
      <p className="m-0">{message}</p>
      <Button type="button" variant="outline" size="sm" onClick={onRetry}>다시 시도</Button>
    </div>
  );
}

/** 이전 쪽을 커서(`before_id`)로 이어 붙인다. 첫 쪽 조회가 새로 오면(다시 시도) 이어 붙인 행을 버린다. */
function useOlderEvents(first: AuthEventPage | undefined) {
  const [more, setMore] = useState<{ base: AuthEventPage; rows: AuthEventRow[]; next: number | null } | null>(null);
  const [state, setState] = useState<"idle" | "loading" | "error">("idle");
  const extra = more && more.base === first ? more : null;
  const next = extra ? extra.next : first?.next_before_id ?? null;

  async function loadMore() {
    if (!first || next === null) return;
    setState("loading");
    try {
      const page = await readJsonFrom<AuthEventPage>(`/api/admin/auth-events?limit=${PAGE}&before_id=${next}`);
      setMore({ base: first, rows: [...(extra?.rows ?? []), ...page.items], next: page.next_before_id });
      setState("idle");
    } catch {
      setState("error");
    }
  }
  return { rows: extra?.rows ?? [], next, state, loadMore };
}

function LoadMoreEvents({ state, onLoad }: { state: "idle" | "loading" | "error"; onLoad: () => void }) {
  const loading = state === "loading";
  return (
    <div className="mt-3 flex flex-wrap items-center gap-2">
      <Button type="button" variant="outline" size="sm" disabled={loading} aria-busy={loading} onClick={onLoad}>
        {loading ? "이전 기록 불러오는 중" : "이전 기록 더 보기"}
      </Button>
      {state === "error" ? <p role="alert" className="m-0 text-sm">이전 기록을 불러오지 못했습니다. 다시 시도하세요.</p> : null}
    </div>
  );
}

/** 로그인 기록: 첫 쪽은 조회 훅, 이후 쪽은 커서로 이어 붙인다. 더 보기 버튼과 이미 본 행은 유지한다. */
function AuthEventsSection({ sessionKey }: { sessionKey: string }) {
  const first = useSettingsQuery({
    sessionKey, queryKey: "admin-auth-events",
    read: async signal => ({
      sessionKey,
      page: await readJsonFrom<AuthEventPage>(`/api/admin/auth-events?limit=${PAGE}`, signal),
    }),
  });
  const older = useOlderEvents(first.data?.page);
  if (first.failed) {
    return <FailureNotice message={failureMessage(first.error, "로그인 기록")} onRetry={first.retry} />;
  }
  return (
    <AuthEventSection sessionKey={sessionKey} rowsSessionKey={first.data?.sessionKey ?? null}
      title="로그인 기록" description="관리 화면 로그인·로그아웃 결과입니다(최신순, KST)."
      rows={first.data ? withReasonLabels([...first.data.page.items, ...older.rows]) : null} loading={first.loading}>
      {first.data && older.next !== null ? <LoadMoreEvents state={older.state} onLoad={() => void older.loadMore()} /> : null}
    </AuthEventSection>
  );
}

/** 제공기관 키 변경: 관리자만 편집한다. 권한 확인 중·실패는 따로 알린다(조회 역할에는 그리지 않는다). */
function KeyEditor({ identity, isAdmin, fields, onSave }: {
  identity: AdminIdentityState; isAdmin: boolean; fields: SecretFieldSpec[]; onSave: (changed: Record<string, string>) => Promise<void>;
}) {
  if (isAdmin) {
    return (
      <SecretSettingsForm title="제공기관 키 변경"
        description="새 키를 입력한 칸만 바꿉니다. 비워 두면 기존 값을 유지하며, 저장한 값은 재시작 없이 30초 안에 수집기·API에 반영됩니다."
        fields={fields} onSave={onSave} />
    );
  }
  if (identity.query.failed) {
    return (
      <SettingsSection title="제공기관 키 변경">
        <FailureNotice message={failureMessage(identity.query.error, "관리 권한")} onRetry={identity.query.retry} />
      </SettingsSection>
    );
  }
  if (!identity.query.loading) return null;
  return (
    <SettingsSection title="제공기관 키 변경">
      <p role="status" className="m-0 text-sm text-muted-foreground">권한 확인 중</p>
    </SettingsSection>
  );
}

function toFields(keys: readonly ProviderKeySetting[]) {
  const fields: SecretFieldSpec[] = keys.map(item => ({
    key: item.key, label: item.label, description: sourceText(item), status: item.status,
  }));
  // 읽기 전용 목록은 설명을 그리지 않으므로 출처(env 이름·DB/env·마지막 변경)를 라벨 아래에 붙인다.
  const statusFields: SecretFieldSpec[] = keys.map(item => ({
    key: item.key, status: item.status,
    label: <>{item.label}<span className="block text-xs font-normal text-muted-foreground">{sourceText(item)}</span></>,
  }));
  return { fields, statusFields };
}

/** 제공기관 키 상태(읽기 전용)와 변경(관리자). */
function ProviderKeySections({ access }: { access: ReturnType<typeof useSettingsSession> }) {
  const { identity, sessionKey } = access;
  const keysQuery = useSettingsQuery({
    sessionKey, queryKey: "admin-settings",
    read: signal => readJsonFrom<SettingsResponse>("/api/admin/settings", signal),
  });
  // 역할은 공용 해석 결과로만 판정한다(common AC-17). 형식 오류·응답 전·조회 실패는 관리자가 아니다.
  // 저장 응답은 같은 조회 결과 위에서만 쓴다. 다시 조회해 새 결과가 오면 서버 값이 이긴다.
  const [saved, setSaved] = useState<{ base: unknown; body: SettingsResponse } | null>(null);
  const current = (saved && saved.base === keysQuery.data ? saved.body : null) ?? keysQuery.data ?? null;
  const keys = current?.provider_keys ?? null;
  const writable = current?.writable ?? false;
  // 응답 전(`pending`)에는 부르지 않는다 — 공용 판정은 false지만 파서 밖 객체라는 개발자 경고를 남긴다.
  const isAdmin = identity.roles.status !== "pending" && hasAdminRole(identity.roles, "admin");

  async function save(changed: Record<string, string>) {
    if (!access.isCurrent() || !isAdmin) throw new Error("세션이 만료되었습니다.");
    const base = keysQuery.data;
    const response = await fetch("/api/admin/settings", {
      method: "PATCH", headers: { "content-type": "application/json" },
      body: JSON.stringify({ provider_keys: changed }),
    });
    setSaved({ base, body: await readJson<SettingsResponse>(response) });
  }

  if (!keys) {
    return (
      <SettingsSection title="제공기관 키 상태">
        {keysQuery.failed ? <FailureNotice message={failureMessage(keysQuery.error, "제공기관 키 상태")} onRetry={keysQuery.retry} />
          : <p role="status" className="m-0 text-sm text-muted-foreground">불러오는 중</p>}
      </SettingsSection>
    );
  }
  const { fields, statusFields } = toFields(keys);
  // 저장이 꺼져 있으면(암호화 key 없음) 누구에게나 읽기 전용 상태와 안내만 보인다.
  if (!writable) {
    return (
      <SecretSettingsForm title="제공기관 키 상태"
        description="수집기와 API가 지금 쓰는 키의 설정 여부입니다."
        fields={statusFields} canEdit={false} readOnlyNotice={WRITES_CLOSED_NOTICE} onSave={async () => undefined} />
    );
  }
  const notice = isAdmin || identity.query.loading ? "상태만 표시합니다. 원문은 표시하지 않습니다." : "관리자만 변경할 수 있습니다.";
  return (
    <>
      <SecretSettingsForm title="제공기관 키 상태"
        description="수집기와 API가 지금 쓰는 키의 설정 여부입니다. 관리 화면에서 저장한 값이 환경 변수보다 우선합니다."
        fields={statusFields} canEdit={false} readOnlyNotice={notice} onSave={async () => undefined} />
      <KeyEditor identity={identity} isAdmin={isAdmin} fields={fields} onSave={save} />
    </>
  );
}

/** 설정: 로그인 기록 · 제공기관 키 상태(읽기 전용) · 제공기관 키 변경(관리자). 공용 `@kor-travel/ui/settings` 구역을 쓴다. */
export function SettingsClient({ view }: { view?: "audit" | "credentials" } = {}) {
  const access = useSettingsSession();
  const { sessionKey, identity, isAdmin } = access;
  return (
    <div data-testid="transport-settings">
      <SettingsBoundary sessionKey={sessionKey} state={access.state}
        deniedMessage="관리자만 변경할 수 있습니다."
        errorFallback={<FailureNotice message={failureMessage(identity.query.error, "관리 권한")} onRetry={access.retry} />}>
        <SettingsWorkspace sections={{
          credentials: view !== "audit" && (
            <div className="grid min-w-0 gap-5">
              {isAdmin ? (
                <div onSubmitCapture={access.guardPasswordSubmit}>
                  <AdminPasswordSection sessionKey={sessionKey} />
                </div>
              ) : null}
              <ProviderKeySections access={access} />
            </div>
          ),
          audit: view !== "credentials" && sessionKey && <AuthEventsSection sessionKey={sessionKey} />,
        }} />
      </SettingsBoundary>
    </div>
  );
}
