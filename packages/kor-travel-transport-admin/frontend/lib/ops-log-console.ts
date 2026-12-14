import { createOpsLogAdapter, type OpsConsoleLogs, type OpsConsoleTimeline } from "@kor-travel/ui/ops";
import { query, readOps } from "./ops-console-client";

// 공용 검증에 Transport의 원천·페이지 크기와 검색 상한 계약만 더한다.
export const { loadLogs: loadTransportLogs, loadTimeline: loadTransportTimeline } = createOpsLogAdapter({
  async loadLogs({ source, minutes, page_size, q, min_level, cursor }, signal) {
    const response = await readOps<OpsConsoleLogs>(
      "logs/console" + query({ source, minutes, page_size, q: q?.trim(), min_level, cursor }), signal,
    );
    const { items, first_cursor } = response.data;
    const { page, sources } = response.meta;
    if (page?.page_size !== page_size || !first_cursor?.trim() ||
        (page.next_cursor != null && !page.next_cursor.trim()) ||
        (source !== "all" && items.some(row => row.source !== source))) {
      throw new Error("로그 목록 응답을 확인할 수 없습니다.");
    }
    // 각 원천의 기본키는 독립적이다. 페이지와 원천 필터가 바뀌어도 같은 행을 식별한다.
    response.data.items = items.map(row => {
      if (typeof row.log_id !== "string" || !row.log_id.trim()) throw new Error("로그 ID가 비어 있습니다.");
      return { ...row, log_id: row.source + ":" + row.log_id };
    });
    if (sources) {
      response.meta.sources = sources.map(row => row.reason === "LOG_SEARCH_TRUNCATED"
        ? { ...row, reason: "LOG_SEARCH_LIMIT" } : row);
    }
    return response;
  },
  loadTimeline: (id, signal) => readOps<OpsConsoleTimeline>("timeline/" + encodeURIComponent(id), signal),
}, { requireFirstCursor: true });
