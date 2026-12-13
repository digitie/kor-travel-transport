// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { ActionRecovery } from "./ops-console-recovery";

const id = "f74553e4-b136-46f6-a731-42fad6543dfa";
const detail = (reason_code: string | null = null) => Response.json({ data: {
  action: "run.cancel", target: { kind: "run", id: "run" }, action_id: id, result: "unknown", reason_code,
} }, { status: 202 });
const overview = (result: string | null) => Response.json({ data: {
  provided: ["recent_actions"], recent_actions: [{ action_id: id, result }],
} });

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test.each([
  ["ACTION_BLOCKED", "차단됨"], ["IDEMPOTENCY_IN_PROGRESS", "처리 중"],
])("409 %s는 일반 오류나 복구 양식 대신 상태를 보여 준다", async (code, label) => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(Response.json({ code, result: "blocked" }, { status: 409 })));
  render(<ActionRecovery id={id} />);
  await screen.findByText(label);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByLabelText("복구 사유")).toBeNull();
  expect(fetch).toHaveBeenCalledTimes(1);
});

test("상세에서 unknown으로 보이는 처리 중 동작은 원장의 미확정 결과를 확인한 후에만 복구를 허용한다", async () => {
  const calls = vi.fn().mockResolvedValueOnce(detail()).mockResolvedValueOnce(overview(null))
    .mockResolvedValueOnce(detail()).mockResolvedValueOnce(overview("unknown"));
  vi.stubGlobal("fetch", calls);
  render(<ActionRecovery id={id} />);
  await screen.findByText("처리 중");
  expect(screen.queryByLabelText("복구 사유")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "상태 다시 조회" }));
  await screen.findByLabelText("복구 사유");
  expect(calls.mock.calls.map(([url]) => url)).toEqual([
    "/api/ops/actions/" + id, "/api/ops/overview", "/api/ops/actions/" + id, "/api/ops/overview",
  ]);
});

test("최근 동작 표본에 같은 ID가 없으면 다른 동작의 미확정 결과를 사용하지 않는다", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(detail()).mockResolvedValueOnce(Response.json({
    data: { recent_actions: [{ action_id: "other", result: "unknown" }] },
  })));
  render(<ActionRecovery id={id} />);
  await screen.findByText(/복구 가능 여부를 확인할 수 없습니다/);
  expect(screen.queryByLabelText("복구 사유")).toBeNull();
});

test("원인 코드가 있는 미확정 결과는 최근 표본 밖에서도 복구할 수 있다", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(detail("DAGSTER_UNKNOWN")));
  render(<ActionRecovery id={id} />);
  await screen.findByLabelText("복구 사유");
  expect(fetch).toHaveBeenCalledTimes(1);
});
