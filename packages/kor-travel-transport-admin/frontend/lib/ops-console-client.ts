import {
  type OpsActionHandlers, type OpsActionOutcome, type OpsActionRunResponse, type OpsLivePollData, type OpsMeta, type OpsPage,
} from "@kor-travel/ui/ops";
import { discardAdminView } from "./admin-logout";
import type { TransportOverview } from "./ops-console-model";

export type Envelope<T> = { data: T; meta: OpsMeta };
type Problem = { result?: OpsActionRunResponse["result"]; code?: string; reason_code?: string; request_id?: string };

export function query(values: Record<string, string | number | boolean | null | undefined>) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) if (value != null && value !== "") search.set(key, String(value));
  return search.size ? `?${search}` : "";
}

// 서버 기본값은 시간 초과까지 제외하므로 취소를 모두 받아 수동 취소만 화면에서 거른다.
export function failurePagePath(pageSize: number, cursor?: string | null, state?: string) {
  return "failures" + query({ state, include_canceled: true, cursor, page_size: pageSize });
}

export function opsHref(view: string, id?: string) {
  return `/ops${query({ view, id })}`;
}

export async function readOps<T>(path: string, signal?: AbortSignal): Promise<Envelope<T>> {
  const response = await fetch(`/api/ops/${path}`, { signal, cache: "no-store" });
  if (!response.ok) {
    const problem = await response.json().catch(() => null) as Problem | null;
    // 관리자 토큰 거부는 코드 없는 404이고, 사라진 호출은 CALL_NOT_FOUND로 구분된다.
    const denied = response.status === 401 || response.status === 403 ||
      (response.status === 404 && (!problem?.code || problem.code === "OPS_UNAVAILABLE"));
    if (denied && !signal?.aborted && /^(calls|logs|timeline|live)(?:[/?]|$)/.test(path)) discardAdminView();
    const id = response.headers.get("x-request-id") ?? problem?.request_id;
    throw new Error(`조회 실패 (${problem?.code ?? response.status})${id ? ` · 요청 ID ${id}` : ""}`);
  }
  return response.json();
}

export const pageFrom = <T>({ data, meta }: Envelope<{ items: T[] }>): OpsPage<T> => ({
  items: data.items, nextCursor: meta.page?.next_cursor, sources: meta.sources,
  liveCursor: meta.live_cursor, ledgerId: meta.ledger_id,
});

async function actionResult(path: string, body?: object, actionId?: string): Promise<OpsActionRunResponse> {
  const response = await fetch(`/api/ops/${path}`, body === undefined ? { cache: "no-store" } : {
    method: "POST",
    headers: { "content-type": "application/json", ...(actionId ? { "idempotency-key": actionId } : {}) },
    body: JSON.stringify(body),
  });
  if (response.ok) {
    const { data } = await response.json() as Envelope<OpsActionOutcome>;
    return { ...data, httpStatus: response.status };
  }
  if (response.status >= 500) throw new Error("동작 결과 확인 불가");
  const problem = await response.json() as Problem;
  const code = problem.reason_code ?? problem.code;
  const result = code === "IDEMPOTENCY_IN_PROGRESS" ? "unknown" : problem.result ?? "rejected";
  return { result, reason_code: code, httpStatus: response.status };
}

export const submitOpsAction: OpsActionHandlers["run"] = ({ actionId, target, ...intent }) => {
  // The catalog key is location-qualified. Transport actions address its single server-configured location.
  const separator = target.kind === "job" ? target.id.indexOf(":") : -1;
  const id = separator === -1 ? target.id : target.id.slice(separator + 1);
  return actionResult("actions", { ...intent, target: { kind: target.kind, id } }, actionId);
};
type ActionDetail = (OpsActionOutcome & { observed?: OpsActionOutcome | null; mayBeProcessing?: boolean })
  | { result: "blocked" | "processing" };

export async function readActionDetail(id: string, signal: AbortSignal): Promise<{ data: ActionDetail }> {
  const response = await fetch("/api/ops/actions/" + encodeURIComponent(id), { signal, cache: "no-store" });
  if (!response.ok) {
    const problem = await response.json().catch(() => null) as Problem | null;
    if (response.status === 409 && problem?.result === "blocked") {
      return { data: { result: problem.code === "IDEMPOTENCY_IN_PROGRESS" ? "processing" : "blocked" } };
    }
    throw new Error("동작 조회 실패 (" + response.status + ")");
  }
  const { data } = await response.json() as Envelope<OpsActionOutcome & { observed?: OpsActionOutcome | null }>;
  if (data.result == null || data.reason_code === "IDEMPOTENCY_IN_PROGRESS") return { data: { result: "processing" } };
  if (data.result !== "unknown" || data.reason_code) return { data };

  // 상세 GET은 만료된 동작과 처리 중인 동작을 모두 unknown으로 반환할 수 있다.
  // 최근 표본으로 구별할 수 없을 때는 수동 복구 요청 시 서버가 원장을 다시 확인한다.
  const overview = await readOps<TransportOverview>("overview", signal).catch(error => {
    if (signal.aborted) throw error;
    return null;
  });
  const recent = overview?.data.recent_actions?.find(row => row.action_id === id);
  if (!recent) return { data: { ...data, mayBeProcessing: true } };
  if (recent.result == null) return { data: { result: "processing" } };
  return { data: { ...data, result: recent.result } };
}

export const checkOpsAction = (id: string) => actionResult(`actions/${encodeURIComponent(id)}`);
export const recoverOpsAction = (id: string, reason: string, confirm_text?: string) =>
  actionResult(`actions/${encodeURIComponent(id)}/recover`, { reason, confirm_text });

export async function getOpsTicket() {
  const response = await fetch("/api/ops/live-ticket", { method: "POST", cache: "no-store" });
  if (response.status === 401 || response.status === 403) discardAdminView();
  if (!response.ok) throw new Error("실시간 연결 승인 실패");
  const { ticket } = await response.json() as { ticket: string };
  return ticket;
}

export async function pollOps(subs: string) {
  const { data } = await readOps<OpsLivePollData>(`live/events${query({ subs })}`);
  return data;
}
