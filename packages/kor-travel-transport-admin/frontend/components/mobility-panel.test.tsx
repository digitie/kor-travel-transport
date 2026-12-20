// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { MobilityPanel } from "./mobility-panel";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function openPanel(dataset: "parking-live" | "specs") {
  const { container } = render(<MobilityPanel dataset={dataset} />);
  const details = container.querySelector("details")!;
  details.open = true;
  await act(async () => { fireEvent(details, new Event("toggle")); });
}

test("새 수집본의 중간 페이지는 표시하지 않고 검색 결과 처음부터 읽는다", async () => {
  const offsets: string[] = [];
  vi.stubGlobal("fetch", async (input: string) => {
    offsets.push(new URL(input, "http://test").searchParams.get("offset")!);
    return Response.json({
      items: [{ name: ["기존", "중간", "새 첫 행"][offsets.length - 1] }],
      collected_at: offsets.length === 1 ? "2026-12-20T00:00:00Z" : "2026-12-20T00:01:00Z",
      has_more: true,
    });
  });
  await openPanel("specs");
  await act(async () => { fireEvent.click(screen.getByText("다음")); });
  expect(offsets).toEqual(["0", "5", "0"]);
  expect(screen.getByRole("status").textContent).toContain("첫 페이지");
  expect(screen.getByText("새 첫 행")).toBeTruthy();
});

test("잔여면은 10분에 만료하고 포커스 복귀 때 다시 조회한다", async () => {
  vi.useFakeTimers();
  let calls = 0;
  vi.stubGlobal("fetch", async () => Response.json({
    items: [{ name: "청사", available_spaces: ++calls }],
    collected_at: new Date(Date.now() - 599000).toISOString(), has_more: false,
  }));
  await openPanel("parking-live");
  expect(screen.getByText(/잔여 1면/)).toBeTruthy();
  await act(async () => { vi.advanceTimersByTime(1000); });
  expect(screen.getByText(/잔여 미제공/)).toBeTruthy();
  await act(async () => { fireEvent.focus(window); });
  expect(screen.getByText(/잔여 2면/)).toBeTruthy();
});

test("검색은 앞뒤 공백을 빼고 첫 페이지에서 시작하며 입력값은 유지한다", async () => {
  const requests: URLSearchParams[] = [];
  vi.stubGlobal("fetch", async (input: string) => {
    requests.push(new URL(input, "http://test").searchParams);
    return Response.json({ items: [{ name: "부산" }], collected_at: "2026-12-20T00:00:00Z", has_more: true });
  });
  await openPanel("specs");
  await act(async () => { fireEvent.click(screen.getByText("다음")); });
  const input = screen.getByRole<HTMLInputElement>("textbox");
  fireEvent.change(input, { target: { value: " 부산 " } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "검색" })); });
  expect(requests.map(params => [params.get("offset"), params.get("q")])).toEqual([
    ["0", ""], ["5", ""], ["0", "부산"],
  ]);
  expect(input.value).toBe(" 부산 ");
});
