import { isValidRequestId, redactText, toKstDate, type CallExplorerProps, type OpsCallRecord,
  type OpsPageRequest } from "@kor-travel/ui/ops";
import { z } from "zod";
import { pageFrom, query, readOps, type Envelope } from "./ops-console-client";

const instant = z.string().refine(value => toKstDate(value) !== null);
const count = z.int().nonnegative();
const method = z.string().regex(/^[!#$%&'*+.^_`|~A-Za-z0-9-]+$/);
const target = z.string().regex(/^[a-zA-Z0-9._:-]{1,200}$/);
const path = z.string().transform(value =>
  /^\/(?![\\/])/.test(value) ? redactText(value.split(/[?#]/, 1)[0]) : "—");
const callId = z.string().regex(/^[A-Za-z0-9_-]{1,200}$/).refine(id => id !== "inbound" && id !== "outbound");

const aggregate = z.object({
  window_from: instant, window_to: instant,
  items: z.array(z.object({
    target, calls: count, errors: count, p95_ms: count.nullish(), last_call_at: instant.nullish(),
    quota: z.object({ used: count, limit: z.int().positive(), resets_at: instant.nullish() }).nullish(),
    quota_exhausted: z.boolean().optional(),
  })).max(200),
});

// JSON 보기·복사에도 공개 열만 전달한다. URL, 원천 endpoint, 사용자·클라이언트는 제외한다.
const inbound = z.object({
  request_log_id: z.string().min(1), request_id: z.string().refine(isValidRequestId),
  at: instant, method, route: path, status: count, duration_ms: count, error_code: z.string().nullish(),
});
const outbound = z.object({
  call_id: callId, target, method, started_at: instant, ended_at: instant, duration_ms: count,
  direction: z.literal("outbound").optional(), operation: path.nullish(), status: count.nullish(),
  attempt: count.optional(), request_id: z.string().nullish(), run_id: z.string().nullish(),
  result_code: z.string().nullish(), error_class: z.string().nullish(),
});
const receipt = z.object({
  id: count, source: z.string(), received_at: instant, parse_status: z.string(), status_code: count.nullish(),
});

// Common의 OpsCallRecord는 url 필수다. 가린 URL도 다시 전달하지 않는다.
function publicCall(row: z.infer<typeof outbound>): OpsCallRecord {
  return { ...row, url: "[REDACTED]" };
}

export const fetchOutbound: CallExplorerProps["fetchOutbound"] = async signal => {
  const { data, meta } = await readOps("calls/outbound", signal);
  const { items, window_from, window_to } = aggregate.parse(data);
  return { data: { targets: items, window_from, window_to }, sources: meta.sources };
};

function checkedPage<T>({ data, meta }: Envelope<{ items: unknown[] }>, { cursor, pageSize }: OpsPageRequest,
  schema: z.ZodType<T>) {
  const next = meta.page?.next_cursor;
  if (meta.page?.page_size !== pageSize ||
      (next != null && (typeof next !== "string" || !next.trim() || next === cursor))) {
    throw new Error("호출 목록의 페이지 정보를 확인할 수 없습니다.");
  }
  const items = z.array(schema).max(pageSize).parse(data.items);
  return pageFrom({ data: { items }, meta });
}

export const fetchCalls: NonNullable<CallExplorerProps["fetchCalls"]> = async (request, signal) => {
  const { cursor, pageSize, filters } = request;
  const response = await readOps<{ items: unknown[] }>(
    "calls/outbound/list" + query({ cursor, page_size: pageSize, target: filters.target }), signal);
  return checkedPage(response, request, outbound.transform(publicCall));
};

export const fetchInbound: NonNullable<CallExplorerProps["fetchInbound"]> = async (request, signal) => {
  const response = await readOps<{ items: unknown[] }>(
    "calls/inbound" + query({ cursor: request.cursor, page_size: request.pageSize }), signal);
  return checkedPage(response, request, inbound);
};

export async function loadCall(id: string, signal: AbortSignal) {
  if (!callId.safeParse(id).success) throw new Error("호출 ID 형식을 확인해 주세요.");
  const { data } = await readOps("calls/" + encodeURIComponent(id), signal);
  const { raw_responses, ...record } = outbound.extend({ raw_responses: z.array(receipt) }).parse(data);
  if (record.call_id !== id) throw new Error("호출 상세를 확인할 수 없습니다.");
  return { data: { call: publicCall(record), receipts: raw_responses } };
}
