import {
  formatKst, opsStatus, type OpsDashboardProps, type OpsDashboardRun, type OpsMeta,
} from "@kor-travel/ui/ops";

import type { ConsoleDiagnostics } from "./dagster";
import { opsHref } from "./ops-console-client";
import type { TransportDataset, TransportFailure } from "./ops-console-model";

type Summary = OpsDashboardProps["summary"];

function activeRun(row: ConsoleDiagnostics["active_runs"][number], at?: string | null): OpsDashboardRun {
  const elapsed = Date.parse(at ?? "") - Date.parse(row.started_at ?? "");
  return {
    id: row.run_id, job: row.job_key, at: row.started_at, status: opsStatus("run", row.status),
    elapsedMs: elapsed >= 0 ? elapsed : null, href: opsHref("run", row.run_id),
  };
}

function scheduleSummary(items: ConsoleDiagnostics["schedules"]) {
  const known = items.every(item => ["RUNNING", "STOPPED"].includes(item.status));
  const enabled = items.filter(item => item.status === "RUNNING");
  const delayed = known && enabled.every(item =>
    formatKst(item.next_tick_at) !== null && typeof item.flags?.overdue === "boolean")
    ? enabled.filter(item => item.flags?.overdue).length : null;
  return { delayed, schedules: known ? enabled.length + "/" + items.length + " 사용" : "상태 확인 불가" };
}

export function pipelineSnapshot(data: ConsoleDiagnostics | null, meta: OpsMeta | undefined, search: string) {
  const active = data?.active_runs;
  const complete = data?.active_limit_reached === false;
  const count = (status: string) => complete && active ? active.filter(row => row.status === status).length : null;
  const { delayed, schedules } = scheduleSummary(data?.schedules ?? []);
  const href = opsHref("dagster");
  const scope = data?.active_limit_reached ? "조회 상한 도달 · 전체 건수 확인 불가" : undefined;
  const summary: Summary = {
    running: { value: count("STARTED"), note: scope, href },
    queued: { value: count("QUEUED"), note: scope, href },
    delayed: { value: data ? delayed : null, href: opsHref("schedules") },
  };
  const query = search.toLowerCase();
  const rows = active?.filter(row => [row.job_key, row.run_id].some(value => value.toLowerCase().includes(query)));
  const app = data ? {
    name: "교통", status: { label: "Dagster 진단 응답", tone: "info" as const }, href, schedules,
    location: data.schedules.find(item => item.code_location)?.code_location ?? undefined,
  } : null;
  return {
    summary, app,
    runs: rows?.slice(0, 25).map(row => activeRun(row, meta?.generated_at)) ?? null,
    runLabel: "활성 실행 · 대기·시작·취소 중 포함" + (data?.active_limit_reached ? " · 조회 표본" : "")
      + (rows ? " · " + (search ? "검색 결과 " : "") + rows.length + "건 중 최대 25건" : ""),
  };
}

export function failureSnapshot(items: TransportFailure[] | undefined, page: OpsMeta["page"]) {
  // 원인별 24시간 발생 수는 취소를 제외한 모든 서명을 읽은 경우에만 합산한다.
  const complete = page && !page.next_cursor && items?.every(row => Number.isInteger(row.count_24h) && row.count_24h >= 0);
  const value = complete && items ? items.reduce((sum, item) => sum + item.count_24h, 0) : null;
  const href = opsHref("failures");
  return {
    summary: { failed24h: { value, href, note: complete ? "취소 제외" : items ? "전체 발생 건수 확인 불가" : undefined } },
    failuresHref: href, failureLabel: "최근 실패 원인 · 취소 제외 · 최대 25개",
    failures: items?.map(item => ({
      id: item.signature, job: item.job_keys.join(", ") || "작업 미제공", href: opsHref("failure", item.signature),
      at: item.last_seen_at, status: opsStatus("alert", item.state), reason: item.reason || item.error_class,
      repeats: item.count_24h == null ? undefined : "24시간 " + item.count_24h + "회",
    })) ?? null,
  };
}

export function datasetNotices(items: TransportDataset[] | undefined) {
  return items?.flatMap(item => {
    if (item.state !== "stale" && item.state !== "failing") return [];
    const reason = item.state === "failing" ? "수집 실패"
      : item.dataset_key === "opinet_browser" ? "유가 읽기 모델 게시 지연" : "자료 지연";
    const at = formatKst(item.actual.last_success_at);
    return [item.label + " · " + reason + " · 마지막 수집 성공 " + (at ? at + " KST" : "확인 불가")];
  });
}
