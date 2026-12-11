// @vitest-environment jsdom
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, expect, test, vi } from "vitest";
import { DagsterOperations, DagsterTables } from "./dagster-operations";
import type { DagsterOverview } from "@/lib/dagster";

afterEach(() => vi.useRealTimers());

const snapshot: DagsterOverview = {
  checkedAt: "2026-09-28T03:20:00Z",
  runs: [{
    runId: "run/with space",
    status: "STARTED",
    jobName: "realtime_collection_job",
    startTime: Date.parse("2026-09-28T03:00:00Z") / 1000,
    endTime: null,
  }],
  schedules: [{
    name: "airport_schedule",
    cronSchedule: "*/5 * * * *",
    pipelineName: "realtime_collection_job",
    scheduleState: { status: "RUNNING" },
  }],
};

test("실행 표와 스케줄 표의 제목·키보드 진입·링크 의미를 유지한다", () => {
  const html = renderToStaticMarkup(<DagsterTables snapshot={snapshot} />);

  expect(html).toContain("최근 실행 · 마지막 확인");
  expect(html).toContain("<h2>스케줄</h2>");
  const document = new DOMParser().parseFromString(html, "text/html");
  expect(document.querySelector('[role="region"][aria-label="최근 Dagster 실행 표"][tabindex="0"]')).not.toBeNull();
  expect(document.querySelector('[role="region"][aria-label="Dagster 스케줄 표"][tabindex="0"]')).not.toBeNull();
  expect(html.match(/scope="col"/g)).toHaveLength(8);
  expect(document.querySelector('[data-slot="dagster-operations-schedule-table"]')).not.toBeNull();
  expect(html).toContain("5분마다");
  const link = html.match(/<a\b[^>]*href="https:\/\/dagster[^>]*>/)?.[0];
  expect(link).toContain('href="https://dagster.digitie.mywire.org/runs/run%2Fwith%20space"');
  expect(link).toContain('target="_blank"');
  expect(link).toContain('rel="noreferrer"');
  expect(link).not.toContain('role="button"');
});

test("경과 시간과 정체 판정은 현재 시각 대신 스냅샷 확인 시각에 고정된다", () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-09-29T03:20:00Z"));
  const html = renderToStaticMarkup(<DagsterTables snapshot={snapshot} />);

  expect(html).toContain("20분 경과 · 정체 의심");
  expect(html).toContain('status warn');
  expect(html).toContain('status on');
  const withoutCheckTime = renderToStaticMarkup(<DagsterTables snapshot={{ ...snapshot, checkedAt: undefined }} />);
  expect(withoutCheckTime).not.toContain("분 경과");
  expect(withoutCheckTime).not.toContain("정체 의심");
});

test("빈 조회 결과와 실패한 실행을 각각 표시한다", () => {
  const empty = renderToStaticMarkup(<DagsterTables snapshot={{ runs: [], schedules: [] }} />);
  expect(empty).toContain("최근 Dagster 실행이 없습니다.");
  expect(empty).toContain("등록된 스케줄이 없습니다.");
  const emptyDocument = new DOMParser().parseFromString(empty, "text/html");
  expect(emptyDocument.querySelectorAll("table")).toHaveLength(2);
  expect(emptyDocument.querySelector('[data-slot="empty"]')).not.toBeNull();

  const failed = renderToStaticMarkup(<DagsterTables snapshot={{
    ...snapshot,
    runs: [{ ...snapshot.runs[0], status: "FAILURE", endTime: snapshot.runs[0].startTime! + 60 }],
  }} />);
  expect(failed).toContain("실패 원인을 불러오지 못했습니다.");
  expect(failed).toContain('status off');
  expect(failed).toContain("1분 경과");
  expect(failed).not.toContain("정체 의심");
});

test("최초 로딩은 새로고침을 막고 상태 안내와 자리표시자를 제공한다", () => {
  const html = renderToStaticMarkup(<DagsterOperations />);
  expect(html).toContain('aria-busy="true"');
  expect(html).toMatch(/<button[^>]*disabled=""/);
  expect(html).toContain("실행 기록을 불러오는 중…");
  expect(html).toContain("스케줄을 불러오는 중…");
  expect(html).not.toContain("최근 Dagster 실행이 없습니다.");
  expect(html.match(/<a\b[^>]*>/)?.[0]).not.toContain('role="button"');
});


test("최근 30건 밖의 active run은 추가하고 중복 실행은 한 번만 표시한다", () => {
  const html = renderToStaticMarkup(<DagsterTables snapshot={{ ...snapshot, activeRuns: [snapshot.runs[0],
    { ...snapshot.runs[0], runId: "old-active", jobName: "old-job" }] }} />);
  expect(html.match(/title="realtime_collection_job"/g)).toHaveLength(1);
  expect(html).toContain('title="old-job"');
});

test.each(["QUEUED", "STARTING", "CANCELING"])("최근 30건 밖의 %s 실행도 표시한다", status => {
  const recent = Array.from({ length: 30 }, (_, index) => ({ ...snapshot.runs[0],
    runId: `completed-${index}`, status: "SUCCESS", endTime: snapshot.runs[0].startTime! + 60 }));
  const html = renderToStaticMarkup(<DagsterTables snapshot={{ ...snapshot, runs: recent,
    activeRuns: [{ ...snapshot.runs[0], runId: `old-${status}`, status, startTime: null }] }} />);
  expect(html).toContain(`/runs/old-${status}`);
  expect(html).not.toContain("정체 의심");
});


test("일반철도 실제 작업 snapshot은 실행·스케줄 모두 기존 한국어 이름으로 표시한다", () => {
 const job="general_rail_timetable_collection_job";
 const html=renderToStaticMarkup(<DagsterTables snapshot={{...snapshot,runs:[{...snapshot.runs[0],jobName:job}],schedules:[{...snapshot.schedules[0],pipelineName:job}]}}/>);
 const doc=new DOMParser().parseFromString(html,"text/html");
 expect(doc.body.textContent?.match(/일반철도 예정 시간표/g)).toHaveLength(2);
 expect(doc.body.textContent).not.toContain(job);
});
