"use client";

import { errorRequestId } from "@/lib/journey";
import { failureNote } from "@/lib/failure-text";
import { ErrorText } from "@kor-travel/ui/request-id-note";
import { useSettingsSession } from "@/components/settings-session";
import {
  AuthEventSection, SettingsBoundary, useSettingsQuery, SecretSettingsForm, AdminPasswordSection, SettingsWorkspace, SettingsSection, providerKeyField, type AuthEventRow, type ProviderKeyItem,
} from "@kor-travel/ui/settings";
import { AdminAccountsSection, type AdminRoleOption } from "@kor-travel/ui/settings-accounts";
import { useState } from "react";

import { Button } from "@/components/ui/button";

type AuthEventPage = { items: AuthEventRow[]; next_before_id: number | null };
/** `GET·PATCH /v1/admin/settings` 응답. `writable=false`면 암호화 키가 없어 DB 키 저장이 꺼져 있다. */
type SettingsResponse = { provider_keys: ProviderKeyItem[]; writable: boolean };
const WRITES_CLOSED_NOTICE = "암호화 키(TRANSPORT_CREDENTIAL_ENCRYPTION_KEY)가 설정되지 않아 제공기관 키를 저장할 수 없습니다. 저장된 값이 없는 키는 환경 변수 값을 쓰고, 저장된 값은 읽지 못해 비어 있습니다. 저장된 값은 지울 수 있습니다.";

const PAGE = 50;

// API가 실제로 나눈 권한(`backend/app/core/admin_roles.py`)을 적는다. id는 계정의 권한과 같아야 한다.
const ACCOUNT_ROLES: readonly AdminRoleOption[] = [
  { id: "admin", label: "관리자", description: "모든 화면. 계정, 키, 수집 시각 변경, 강제 종료, 백업, 로그인 기록" },
  { id: "operator", label: "운영자", description: "조회, 수집과 작업 실행, 좌표와 역 매핑 보정" },
];

/** 키 저장을 거절한 이유(API의 `code`). 모르는 코드는 공용 화면의 기본 문구로 보인다. */
const KEY_ERRORS: Record<string, string> = {
  INVALID_PROVIDER_KEY: "키는 공백 없는 영문·숫자·기호 8~1024자로 입력하세요.",
  PROVIDER_KEYS_BUSY: "다른 요청이 키를 바꾸는 중입니다. 잠시 뒤 다시 시도하세요.",
  SECRET_KEY_MISSING: "암호화 키가 없어 저장할 수 없습니다.",
};

class HttpError extends Error {
  constructor(readonly status: number, readonly code?: unknown, readonly requestId?: string) { super(String(status)); }
}

async function readJson<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const problem = await response.json().catch(() => null) as { code?: unknown } | null;
    throw new HttpError(response.status, problem?.code, errorRequestId(response, problem));
  }
  return (await response.json()) as T;
}

async function readJsonFrom<T>(url: string, signal?: AbortSignal): Promise<T> {
  return readJson<T>(await fetch(url, { cache: "no-store", signal }));
}

/** 권한이 없는 것(403)은 일반 실패와 구분해 알린다. */
function failureMessage(error: unknown, what: string) {
  const status = error instanceof Error ? (error as { status?: unknown }).status : undefined;
  return failureNote(status === 403
    ? `${what}을(를) 볼 권한이 없습니다. 관리자에게 이 계정의 권한을 확인해 달라고 하세요.`
    : `${what}을(를) 불러오지 못했습니다.`, error);
}

function FailureNotice({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div role="alert" className="grid justify-items-start gap-2 text-sm">
      <p className="m-0"><ErrorText>{message}</ErrorText></p>
      <Button type="button" variant="outline" size="sm" onClick={onRetry}>다시 시도</Button>
    </div>
  );
}

/** 이전 쪽을 커서(`before_id`)로 이어 붙인다. 첫 쪽 조회가 새로 오면(다시 시도) 이어 붙인 행을 버린다. */
function useOlderEvents(first: AuthEventPage | undefined) {
  const [more, setMore] = useState<{ base: AuthEventPage; rows: AuthEventRow[]; next: number | null } | null>(null);
  const [state, setState] = useState<"idle" | "loading" | "error">("idle");
  const [error, setError] = useState("");
  const extra = more && more.base === first ? more : null;
  const next = extra ? extra.next : first?.next_before_id ?? null;

  async function loadMore() {
    if (!first || next === null) return;
    setState("loading");
    try {
      const page = await readJsonFrom<AuthEventPage>(`/api/admin/auth-events?limit=${PAGE}&before_id=${next}`);
      setMore({ base: first, rows: [...(extra?.rows ?? []), ...page.items], next: page.next_before_id });
      setState("idle");
    } catch (reason) {
      setError(failureNote("이전 기록을 불러오지 못했습니다. 다시 시도하세요.", reason));
      setState("error");
    }
  }
  return { rows: extra?.rows ?? [], next, state, error, loadMore };
}

function LoadMoreEvents({ state, error, onLoad }: { state: "idle" | "loading" | "error"; error: string; onLoad: () => void }) {
  const loading = state === "loading";
  return (
    <div className="mt-3 flex flex-wrap items-center gap-2">
      <Button type="button" variant="outline" size="sm" loading={loading} onClick={onLoad}>
        이전 기록 더 보기
      </Button>
      {state === "error" ? <p role="alert" className="m-0 text-sm"><ErrorText>{error}</ErrorText></p> : null}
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
    return <SettingsBoundary sessionKey={sessionKey} state="error"
      errorMessage={failureMessage(first.error, "로그인 기록")} onRetry={first.retry} />;
  }
  return (
    <AuthEventSection sessionKey={sessionKey} rowsSessionKey={first.data?.sessionKey ?? null}
      title="로그인 기록" description="관리 화면 로그인·로그아웃 결과입니다(최신순, KST)."
      rows={first.data ? [...first.data.page.items, ...older.rows] : null} loading={first.loading}>
      {first.data && older.next !== null ? <LoadMoreEvents state={older.state} error={older.error} onLoad={() => void older.loadMore()} /> : null}
    </AuthEventSection>
  );
}

/** 제공기관 키 상태(읽기 전용)와 변경(관리자). */
function ProviderKeySections({ access }: { access: ReturnType<typeof useSettingsSession> }) {
  const { sessionKey, isAdmin } = access;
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

  /** `null`은 저장한 값을 지운다. */
  async function change(changed: Record<string, string | null>) {
    if (!access.isCurrent() || !isAdmin) throw new Error("세션이 만료되었습니다.");
    const base = keysQuery.data;
    const response = await fetch("/api/admin/settings", {
      method: "PATCH", headers: { "content-type": "application/json" },
      body: JSON.stringify({ provider_keys: changed }),
    });
    const body = await readJson<SettingsResponse>(response);
    if (access.isCurrent()) setSaved({ base, body });
  }

  if (!keys) {
    return (
      <SettingsSection title="제공기관 API 키">
        <SettingsBoundary sessionKey={sessionKey} state={keysQuery.failed ? "error" : "loading"}
          errorMessage={failureMessage(keysQuery.error, "제공기관 키 상태")} onRetry={keysQuery.retry} />
      </SettingsSection>
    );
  }
  // 같은 목록을 두 번 그리지 않는다. 조회 역할에도 출처·마지막 변경 시각을 남긴다.
  const editable = writable && isAdmin;
  return (
    <SecretSettingsForm title="제공기관 API 키"
      description={editable
        ? "입력한 키만 변경합니다. 저장한 값은 환경 변수보다 우선하며 30초 안에 수집기와 API에 반영됩니다."
        : "수집기와 API가 지금 쓰는 키의 설정 여부입니다. 관리 화면에서 저장한 값이 환경 변수보다 우선합니다."}
      fields={keys.map(providerKeyField)} canEdit={editable}
      readOnlyNotice={writable ? undefined : WRITES_CLOSED_NOTICE} onSave={change}
      onClear={isAdmin ? key => change({ [key]: null }) : undefined}
      errorMessage={error => error instanceof HttpError ? KEY_ERRORS[String(error.code)] : null} />
  );
}

/** 설정: 제공기관 키, 비밀번호와 계정, 로그인 기록. 공용 `@kor-travel/ui/settings` 구역을 쓴다. 바꾸는 일과 로그인 기록은 관리자만 한다. */
export function SettingsClient({ view }: { view?: "audit" | "credentials" } = {}) {
  const access = useSettingsSession();
  const { sessionKey, identity, isAdmin } = access;
  // "비밀번호·키"에서 관리자의 비밀번호는 계정 구역 안에 있다.
  const ownPassword = view !== "audit" && !(view === "credentials" && isAdmin);
  return (
    <div data-testid="transport-settings" className="grid min-w-0 gap-4">
      {/* 창에 돌아와도 열린 임시 비밀번호 창이 남도록 세션 경계 밖에 둔다. */}
      {view === "credentials" ? <AdminAccountsSection session={access} roles={ACCOUNT_ROLES} /> : null}
      <SettingsBoundary sessionKey={sessionKey} state={access.state}
        deniedMessage="관리자만 변경할 수 있습니다."
        errorFallback={<FailureNotice message={failureMessage(identity.query.error, "관리 권한")} onRetry={access.retry} />}>
        <SettingsWorkspace sections={{
          providers: view !== "audit" && <ProviderKeySections access={access} />,
          credentials: ownPassword && (
            <div onSubmitCapture={access.guardPasswordSubmit}>
              <AdminPasswordSection sessionKey={sessionKey} title="내 비밀번호" />
            </div>
          ),
          audit: view !== "credentials" && sessionKey && (isAdmin
            ? <AuthEventsSection sessionKey={sessionKey} />
            : view === "audit" && <p role="status" className="m-0 text-sm">로그인 기록은 관리자만 볼 수 있습니다.</p>),
        }} />
      </SettingsBoundary>
    </div>
  );
}
