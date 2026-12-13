import {
  isValidRequestId, OPS_LOG_LEVELS, OPS_LOG_SOURCES,
  type OpsConsoleLogs, type OpsConsoleTimeline, type OpsLogConsoleProps,
} from "@kor-travel/ui/ops";
import { query, readOps } from "./ops-console-client";

// 조회 함수의 참조를 유지한다. 필터·페이지 변경 및 상세 닫기에 따른 취소는 공용 콘솔이 맡는다.
export const loadTransportLogs: OpsLogConsoleProps["loadLogs"] = async (
  { source, minutes, page_size, q, min_level, cursor }, signal,
) => {
  const response = await readOps<OpsConsoleLogs>(
    "logs/console" + query({ source, minutes, page_size, q: q?.trim(), min_level, cursor }), signal,
  );
  const { items, first_cursor } = response.data;
  const page = response.meta.page;
  if (!Array.isArray(items) || items.length > page_size || page?.page_size !== page_size ||
      items.some(row => !OPS_LOG_SOURCES.includes(row.source) || !OPS_LOG_LEVELS.includes(row.level) ||
        (source !== "all" && row.source !== source)) ||
      (first_cursor != null && (typeof first_cursor !== "string" || !first_cursor.trim())) ||
      (page.next_cursor != null && (typeof page.next_cursor !== "string" || !page.next_cursor.trim() ||
        page.next_cursor === cursor || page.next_cursor === first_cursor))) {
    throw new Error("로그 목록 응답을 확인할 수 없습니다.");
  }
  return response;
};

export const loadTransportTimeline: OpsLogConsoleProps["loadTimeline"] = async (requestId, signal) => {
  if (!isValidRequestId(requestId)) throw new Error("요청 ID 형식을 확인해 주세요.");
  const response = await readOps<OpsConsoleTimeline>("timeline/" + encodeURIComponent(requestId), signal);
  // meta.request_id는 이번 조회의 추적 ID다. 대상 ID가 다르면 상세를 표시하지 않는다.
  if (response.data.request_id !== requestId || !Array.isArray(response.data.items) ||
      response.data.items.some(item => item.kind === "request" && item.ref !== requestId)) {
    throw new Error("요청 타임라인을 확인할 수 없습니다.");
  }
  return response;
};
