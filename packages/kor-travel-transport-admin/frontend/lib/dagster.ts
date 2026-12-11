import type { DagsterOperationRequest } from "./dagster-scope";

export type DagsterRun ={ runId: string; status: string; jobName: string; startTime: number | null; endTime: number | null; tags?: { key: string; value: string }[]; errorMessage?: string | null };
export type DagsterSchedule = { name: string; cronSchedule: string; pipelineName: string; scheduleState: { status: string } };
export type DagsterOverview = { runs: DagsterRun[]; activeRuns?: DagsterRun[]; schedules: DagsterSchedule[]; checkedAt?: string; warning?: string };
export const JOB_LABELS: Record<string, string> = { realtime_collection_job: "실시간 수집 (공항 주차·고속도로)", fuel_collection_job: "주유소·유가", rail_reference_collection_job: "철도·도시철도 기준정보", maritime_reference_collection_job: "여객항구 기준정보", ferry_timetable_collection_job: "여객선 10일 시간표", bus_reference_collection_job: "고속·시외버스 터미널" };
export function statusLabel(value: string): string {
  const key = value.toLowerCase();
  if (key.startsWith("shared_job_")) return `공동 작업 ${statusLabel(key.slice(11))}`;
  if (key === "throttled") return "호출 보호 대기";
  return ({ success: "성공", failure: "실패", failed: "실패", partial: "일부 실패", partial_success: "일부 실패", started: "진행 중", starting: "시작 중", running: "진행 중", queued: "대기 중", disabled: "비활성", stopped: "중지", canceled: "취소", canceling: "취소 중", skipped: "실행 건너뜀", not_collected: "수집 이력 없음", on_demand: "요청 시 조회", unconnected: "미연결" } as Record<string, string>)[key] ?? "상태 확인 필요";
}
JOB_LABELS.general_rail_timetable_collection_job = "일반철도 예정 시간표";
JOB_LABELS.kric_timetable_collection_job = "도시철도 예정 시간표";
JOB_LABELS.general_rail_timetable_collection_job = "일반철도 예정 시간표";
JOB_LABELS.place_location_collection_job = "시설 좌표 보강 (VWorld)";
JOB_LABELS.kakao_place_location_collection_job = "시설 좌표 보강 (Kakao)";
JOB_LABELS.rest_area_reference_collection_job = "휴게소 기준정보";
JOB_LABELS.rest_area_fuel_price_collection_job = "휴게소 유가";
JOB_LABELS.rest_area_food_collection_job = "휴게소 먹거리";
JOB_LABELS.vadahub_reference_collection_job = "배편 항로·시설 기준자료";
/** 코드에서 없어진 job → 그 일을 이어받은 job. 옛 실행 이력의 라벨과 재시도 안내에 쓴다(2026-12-11 5분 수집 통합). */
export const RETIRED_JOBS: Record<string, string> = { airport_collection_job: "realtime_collection_job", highway_collection_job: "realtime_collection_job" };
JOB_LABELS.airport_collection_job = "공항 주차·요금 (옛 작업)";
JOB_LABELS.highway_collection_job = "고속도로 소통·돌발 (옛 작업)";
/** 지금 코드에 없는 job의 실행을 재시도하려 할 때의 안내. */
export function retiredJobMessage(job: string): string {
  const next = RETIRED_JOBS[job];
  const label = JOB_LABELS[job] ?? job;
  return next
    ? `${label}은 ${JOB_LABELS[next] ?? next}에 합쳐져 더 이상 없습니다. 작업 목록에서 ${JOB_LABELS[next] ?? next}을 새로 실행하세요.`
    : `${label}은 지금 코드에 없는 작업이라 다시 실행할 수 없습니다. 작업 목록에서 새로 실행하세요.`;
}
export function jobBudgetSeconds(job: string) { return ["ferry_timetable_collection_job", "kric_timetable_collection_job"].includes(job) ? 4 * 3600 : job === "fuel_collection_job" ? 2 * 3600 + 600 : job.includes("reference") ? 3600 : 600; }
export function scheduleDescription(cron: string) {
  const [minute, hour, day, month, weekday] = cron.split(" ");
  if (day !== "*" || month !== "*" || weekday !== "*") return "개별 실행 규칙 (상세 확인)";
  if (minute?.startsWith("*/") && hour === "*") return `${minute.slice(2)}분마다`;
  if (/^\d+$/.test(minute ?? "") && hour?.startsWith("*/")) return `${hour.slice(2)}시간마다 ${minute}분`;
  if (/^\d+$/.test(minute ?? "") && /^\d+(,\d+)*$/.test(hour ?? "")) return `매일 ${hour.split(",").map((value) => `${value.padStart(2, "0")}:${minute.padStart(2, "0")}`).join(" · ")}`;
  return "개별 실행 규칙 (상세 확인)";
}
export function runStalled(run: DagsterRun, now = Date.now()) { return run.status === "STARTED" && run.startTime != null && now / 1000 - run.startTime >= (Number(run.tags?.find(tag => tag.key === "dagster/max_runtime")?.value) || jobBudgetSeconds(run.jobName)); }
export async function getDagsterOverview(signal?: AbortSignal): Promise<DagsterOverview> {
  signal?.throwIfAborted();
  // 공용 Dagster webserver다 — query 본문과 이 location의 범위는 proxy가 채운다(lib/dagster-scope.ts).
  const request: DagsterOperationRequest = { operationName: "TransportDagsterOverview" };
  const response = await fetch("/api/dagster/graphql", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(request), cache: "no-store", signal });
  if (!response.ok) throw new Error("Dagster 연결에 실패했습니다. 다시 조회해 주세요.");
  const payload = await response.json() as { errors?: unknown[]; data?: { repositoryOrError: { __typename: string; schedules?: DagsterSchedule[] }; runsOrError: { __typename: string; results?: DagsterRun[] }; activeRuns?: { __typename: string; results?: DagsterRun[] } } };
  if (payload.errors?.length || payload.data?.repositoryOrError?.__typename !== "Repository" || payload.data?.runsOrError?.__typename !== "Runs" || payload.data?.activeRuns?.__typename !== "Runs") throw new Error("Dagster 작업 목록을 확인하지 못했습니다.");
  signal?.throwIfAborted();
  return { warning: (payload.data.activeRuns.results?.length ?? 0) >= 1000 ? "진행 중 실행이 조회 상한 1000건에 도달했습니다. Dagster UI에서 전체 목록을 확인하세요." : undefined, checkedAt: new Date().toISOString(), schedules: payload.data.repositoryOrError.schedules ?? [], runs: payload.data.runsOrError.results ?? [], activeRuns: payload.data.activeRuns.results ?? [] };
}


export type DagsterRunFailureDetail = { message: string | null; complete: boolean };
type RunEvent = { __typename: string; message?: string; diagnostic?: boolean };

export async function getRunFailure(runId: string, signal?: AbortSignal): Promise<DagsterRunFailureDetail> {
  signal?.throwIfAborted();
  const deadline = performance.now() + 15_000;
  const timeout = AbortSignal.timeout(15_000);
  const boundedSignal = signal ? AbortSignal.any([signal, timeout]) : timeout;
  let cursor: string | null = null;
  let lastStepMessage: string | null = null;
  let lastStepDiagnostic = false;
  const message = (event: RunEvent) => String(event.message ?? "실패 원인을 Dagster에서 확인하세요.").slice(0, 2000);
  // 사용자가 선택한 실행 하나만 순차 조회한다. 한 page와 마지막 요약만 보존한다.
  for (let page = 0; page < 20; page++) {
    boundedSignal.throwIfAborted();
    if (performance.now() >= deadline) throw new Error("실패 원인 조회 시간이 초과됐습니다.");
    const request: DagsterOperationRequest = { operationName: "TransportDagsterRunFailure", variables: { runId, cursor } };
    const response = await fetch("/api/dagster/graphql", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(request), cache: "no-store", signal: boundedSignal });
    if (!response.ok) throw new Error("실패 원인을 조회하지 못했습니다. 다시 조회해 주세요.");
    const payload = await response.json();
    boundedSignal.throwIfAborted();
    if (performance.now() >= deadline) throw new Error("실패 원인 조회 시간이 초과됐습니다.");
    if (payload.errors?.length || payload.data?.runsOrError?.__typename !== "Runs") throw new Error("실행 로그를 읽지 못했습니다.");
    const connection = payload.data.runsOrError.results?.[0]?.eventConnection;
    if (!connection || !Array.isArray(connection.events)) throw new Error("선택한 실행의 로그를 찾지 못했습니다.");
    const events = connection.events as RunEvent[];
    const stepFailure = events.filter(event => event.__typename === "ExecutionStepFailureEvent").at(-1);
    if (stepFailure) { lastStepMessage = message(stepFailure); lastStepDiagnostic = stepFailure.diagnostic === true; }
    const runFailure = events.find(event => event.__typename === "RunFailureEvent");
    if (runFailure) return { message: lastStepDiagnostic ? lastStepMessage : message(runFailure), complete: true };
    if (!connection.hasMore) return { message: lastStepMessage, complete: true };
    if (!connection.cursor || connection.cursor === cursor) throw new Error("실행 로그의 다음 페이지를 확인하지 못했습니다.");
    cursor = connection.cursor;
  }
  return { message: lastStepMessage, complete: false };
}
