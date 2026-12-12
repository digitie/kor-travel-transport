import type {
  OpsAllowedAction, OpsCatalogJob, OpsDagsterCatalog, OpsDatasetItem, OpsFailureSignature,
  OpsJobDetail, OpsOverviewAction, OpsOverviewData, OpsRunDetail, OpsRunListItem, OpsRunStatus,
  OpsScheduleItem, OpsStepStatus,
} from "@kor-travel/ui/ops";

type Run = Omit<OpsRunListItem, "status" | "signature" | "trigger"> & {
  status: string; trigger_kind: string | null; trigger_name: string | null; max_runtime_ms?: number | null;
};
type Job = Omit<OpsCatalogJob, "last_runs"> & { last_runs: Run[]; allowed_actions: OpsAllowedAction[] };
const runStatuses = new Set<string>(["QUEUED", "NOT_STARTED", "STARTING", "STARTED", "CANCELING", "SUCCESS", "FAILURE", "CANCELED"]);
const isRunStatus = (value: string): value is OpsRunStatus => runStatuses.has(value);
const stepStatus: Record<string, OpsStepStatus> = {
  IN_PROGRESS: "RUNNING", NOT_STARTED: "PENDING", SUCCESS: "SUCCEEDED", FAILURE: "FAILED",
  SKIPPED: "SKIPPED", UP_FOR_RETRY: "RETRYING",
};
const trigger = (run: Run) => run.trigger_kind ? { kind: run.trigger_kind, name: run.trigger_name } : null;
export const runItems = (items: Run[]): OpsRunListItem[] => items.flatMap(run =>
  isRunStatus(run.status) ? [{ ...run, status: run.status, signature: null, trigger: trigger(run) }] : []);
export type RunList = { items: Run[] };

export type TransportOverview = {
  open_signatures: number; running_runs: number | null; stalled_runs: number | null;
  stale_datasets: number; provided: string[];
  recent_actions: (Omit<OpsOverviewAction, "target" | "action_id" | "result"> & {
    target_kind: string; target_id: string; action_id: string | null; result: OpsOverviewAction["result"] | null;
  })[];
};
function card(count: number | null) {
  return count === null ? null : { count, items: [] };
}
export function overview(data: TransportOverview): OpsOverviewData {
  return {
    provided: (["open_signatures", "running_runs", "stalled_runs", "sla_exceeded_datasets", "recent_actions"] as const)
      .filter(key => data.provided.includes(key === "sla_exceeded_datasets" ? "stale_datasets" : key)),
    open_signatures: card(data.open_signatures), running_runs: card(data.running_runs),
    stalled_runs: card(data.stalled_runs), sla_exceeded_datasets: card(data.stale_datasets),
    recent_actions: data.recent_actions.flatMap(row => row.action_id && row.result ? [{
      ...row, action_id: row.action_id, result: row.result, target: { kind: row.target_kind, id: row.target_id },
    }] : []),
  };
}

export type TransportCatalog = {
  locations: (Omit<OpsDagsterCatalog["locations"][number], "assets_stale" | "error_code" | "updated_at" | "jobs"> & { jobs: Job[] })[];
};
export function catalog(data: TransportCatalog): OpsDagsterCatalog {
  return { locations: data.locations.map(location => ({
    ...location, assets_stale: null, error_code: null, updated_at: null,
    jobs: location.jobs.map(job => ({ ...job, last_runs: runItems(job.last_runs) })),
  })) };
}

export type TransportJob = {
  job: Job; recent_runs: Run[]; trigger_counts_30d: Record<string, number>;
  signature_counts_30d: Record<string, number>; resource_usage_provided: boolean;
};
export function jobDetail(data: TransportJob): OpsJobDetail {
  return {
    ...data.job, location: data.job.job_key.split(":", 1)[0], assets: [],
    policy: { concurrency_key: null, max_runtime_ms: null, retry: null, schedules: [], tags: {} },
    duration_trend: runItems(data.recent_runs),
    failure_causes: Object.entries(data.signature_counts_30d).map(([signature, count]) => ({ signature, count })),
    trigger_distribution: Object.entries(data.trigger_counts_30d).map(([kind, count]) => ({ kind, count })),
    resource_usage_provided: data.resource_usage_provided,
  };
}

export type TransportRun = Pick<OpsRunDetail, "signature" | "same_signature_count_30d" | "allowed_actions"> & {
  run: Run; tags: Record<string, string>; parent_run_id: string | null;
  failure_reason: string | null; failure_message: string | null;
  steps: { step_key: string; status: string; started_at: string | null; ended_at: string | null }[];
};
export function runDetail(data: TransportRun): OpsRunDetail | null {
  const run = data.run;
  if (!isRunStatus(run.status)) return null;
  return {
    ...data, event_cursor: null, stall: null,
    run: {
      ...run, status: run.status, trigger: trigger(run), elapsed_ms: run.duration_ms, tags: data.tags,
      parent_run_id: data.parent_run_id, created_at: null, attempt: null, max_runtime_ms: run.max_runtime_ms ?? null,
      process: null, root_run_id: null,
    },
    steps: data.steps.flatMap(step => stepStatus[step.status] ? [{
      ...step, status: stepStatus[step.status], attempts: [],
    }] : []),
    failure: data.failure_reason ? {
      reason: data.failure_reason,
      chain: [{ level: "run", at: run.ended_at, code: data.failure_reason }, ...(data.failure_message ? [{
        level: "exception" as const, class: data.failure_reason, message: data.failure_message,
      }] : [])],
    } : null,
  };
}

export type TransportSchedule = Omit<OpsScheduleItem, "status" | "default_status" | "holds" | "flags" | "src_ver" | "last_tick"> & {
  status: string; default_status: string | null; flags: Partial<OpsScheduleItem["flags"]>;
  last_tick: { at?: string | null; status?: string | null; run_id?: string | null } | null;
};
const isScheduleStatus = (value: string | null): value is OpsScheduleItem["status"] => value === "RUNNING" || value === "STOPPED";
export function schedules(items: TransportSchedule[]): OpsScheduleItem[] {
  return items.flatMap(item => isScheduleStatus(item.status) ? [{
    ...item, status: item.status, default_status: isScheduleStatus(item.default_status) ? item.default_status : null,
    flags: { override: !!item.flags.override, overdue: !!item.flags.overdue }, holds: [], src_ver: "",
    last_tick: item.last_tick?.at && item.last_tick.status ? {
      at: item.last_tick.at, status: item.last_tick.status, run_id: item.last_tick.run_id ?? null, error_code: null,
    } : null,
  }] : []);
}

export type TransportFailure = Omit<OpsFailureSignature, "reason" | "upstream" | "delivery"> & {
  reason: string | null; delivery: (Omit<NonNullable<OpsFailureSignature["delivery"]>, "at"> & { sent_at: string | null }) | null;
};
export const failure = (item: TransportFailure): OpsFailureSignature => ({
  ...item, reason: item.reason ?? "UNKNOWN", upstream: null,
  delivery: item.delivery ? { ...item.delivery, at: item.delivery.sent_at } : null,
});

export type TransportDataset = Pick<OpsDatasetItem, "dataset_key" | "label" | "state" | "allowed_actions"> & {
  policy: Partial<OpsDatasetItem["policy"]>; actual: Partial<OpsDatasetItem["actual"]>;
  flags: Partial<OpsDatasetItem["flags"]>; consecutive_failures: number | null;
};
export function dataset(item: TransportDataset): OpsDatasetItem {
  return {
    ...item, completeness: null, cooldown_until: null, quota: null,
    consecutive_failures: item.consecutive_failures ?? 0,
    policy: { expected_interval_ms: null, sla_ms: null, revision: 1, ...item.policy },
    actual: { last_attempt_at: null, last_success_at: null, observed_interval_p50_ms: null, ...item.actual },
    flags: { cooldown: false, quarantined: false, quota_exhausted: false, ...item.flags },
  };
}
