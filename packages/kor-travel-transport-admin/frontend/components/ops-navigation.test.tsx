// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { OpsConsole } from "./ops-console";
import { OpsExtensionHeader, TransportOpsNavigation } from "./ops-navigation";

const nav = () => within(screen.getByRole("navigation", { name: "운영 콘솔 화면" }));

function advertise(...capabilities: string[]) {
  const fetchMock = vi.fn().mockResolvedValueOnce(Response.json({ data: { capabilities, topics: [] } }));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("공통 순서와 기존 쿼리 경로를 유지하고 앱 확장은 한 번씩만 표시한다", () => {
  render(<TransportOpsNavigation active="request"
    capabilities={["logs", "calls", "resources", "dagster", "datasets", "failures", "overview"]} />);
  const links = nav().getAllByRole("link");
  expect(links.map(link => [link.textContent, link.getAttribute("href")])).toEqual([
    ["운영 개요", "/ops?view=overview"], ["Dagster 카탈로그", "/ops?view=dagster"],
    ["실패 알림", "/ops?view=failures"], ["스케줄·센서", "/ops?view=schedules"],
    ["데이터셋 신선도", "/ops?view=datasets"], ["자원·실시간 지표", "/ops?view=resources"],
    ["API 호출", "/ops?view=calls"], ["로그", "/ops?view=logs"], ["요청 추적", "/ops?view=request"],
    ["수집 상태", "/ops/x/collections"], ["주소 갱신", "/ops/x/address-refresh"],
  ]);
  expect(nav().getByRole("link", { current: "page" }).textContent).toBe("요청 추적");
});

test.each([
  ["run", "dagster", "Dagster 카탈로그"], ["job", "dagster", "Dagster 카탈로그"],
  ["failure", "failures", "실패 알림"], ["call", "calls", "API 호출"], ["action", "overview", "운영 개요"],
])("%s 상세는 부모를 선택하고 ID가 없으면 상세 조회를 하지 않는다", async (view, capability, label) => {
  const fetchMock = advertise(capability);
  render(<OpsConsole view={view} id="" liveUrl={null} />);
  await screen.findByText("이 운영 화면을 사용할 수 없습니다.");
  expect(nav().getByRole("link", { current: "page" }).textContent).toBe(label);
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("교통 - " + label);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

test("로그 권한이 없으면 요청 추적 링크와 직접 접근의 타임라인 조회를 막는다", async () => {
  const fetchMock = advertise("calls");
  render(<OpsConsole view="request" id="f8cf702e-5749-43b1-9443-017711876402" liveUrl={null} />);
  await screen.findByText("이 운영 화면을 사용할 수 없습니다.");
  expect(nav().queryByRole("link", { name: "요청 추적" })).toBeNull();
  expect(fetchMock.mock.calls.map(([url]) => url)).toEqual(["/api/ops/capabilities"]);
});

test.each(["collections", "address-refresh"] as const)("%s 확장에서도 콘솔 화면을 전환할 수 있다", async section => {
  advertise("dagster");
  render(<OpsExtensionHeader section={section} />);
  await nav().findByRole("link", { name: "스케줄·센서" });
  expect(nav().getByRole("link", { current: "page" }).getAttribute("href")).toBe("/ops/x/" + section);
  expect(nav().queryByRole("link", { name: "요청 추적" })).toBeNull();
});
