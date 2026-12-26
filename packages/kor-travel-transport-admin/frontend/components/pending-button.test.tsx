// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { ActionRecovery } from "./ops-console-recovery";
import { ManualLocationEditor } from "./place-inspector";
import { Button } from "./ui/button";
import type { Place } from "@/lib/journey";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

/** 입력 칸의 Enter. 브라우저는 폼의 첫 제출 단추를 누른 것으로 다룬다. */
const enter = (input: HTMLElement) => act(async () => input.closest("form")!.querySelector<HTMLButtonElement>('button[type="submit"]')!.click());
const type = (input: HTMLElement, value: string) => fireEvent.change(input, { target: { value } });
const submit = (input: HTMLElement) => act(async () => { fireEvent.submit(input.closest("form")!); });

/** 끝나지 않는 요청. 보내는 동안의 화면을 본다. */
const pending = () => new Promise<Response>(() => {});

test("진행 중인 공용 단추는 초점을 지키고, 눌러도 Enter를 쳐도 폼을 다시 보내지 않는다", async () => {
  const sent = vi.fn((event: { preventDefault(): void }) => event.preventDefault());
  const form = (loading: boolean) => <form onSubmit={sent}><input aria-label="값" /><Button type="submit" loading={loading}>보내기</Button></form>;
  const { rerender } = render(form(false));
  screen.getByRole("button", { name: "보내기" }).focus(); await enter(screen.getByLabelText("값")); expect(sent).toHaveBeenCalledTimes(1);
  rerender(form(true));
  const button = screen.getByRole<HTMLButtonElement>("button", { name: "보내기" });
  expect(document.activeElement).toBe(button); expect(button.disabled).toBe(false); expect(button.getAttribute("aria-busy")).toBe("true");
  await act(async () => button.click()); await enter(screen.getByLabelText("값"));
  expect(sent).toHaveBeenCalledTimes(1);
});

test("좌표를 저장하는 동안에는 Enter로도, 폼을 바로 제출해도 한 번만 보낸다", async () => {
  const fetchMock = vi.fn(pending); vi.stubGlobal("fetch", fetchMock);
  const place = { id: 7, kind: "ferry_port", source: "komsa", provider_id: "P1", name: "시험항", latitude: 34.5, longitude: 126.5 } as unknown as Place;
  render(<ManualLocationEditor place={place} onSaved={() => {}} onReload={() => {}} />);
  const note = screen.getByLabelText("확인 근거");
  type(note, "공식 지도와 대조"); await enter(note); expect(fetchMock).toHaveBeenCalledTimes(1);
  await enter(note); await submit(note);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

test("복구 요청을 보내는 동안에는 Enter로도, 폼을 바로 제출해도 한 번만 보낸다", async () => {
  const id = "f74553e4-b136-46f6-a731-42fad6543dfa";
  const fetchMock = vi.fn<(...args: unknown[]) => Promise<Response>>(pending)
    .mockResolvedValueOnce(Response.json({ data: { action: "run.cancel", target: { kind: "run", id: "run" }, action_id: id, result: "unknown", reason_code: null } }, { status: 202 }))
    .mockResolvedValueOnce(Response.json({ data: { recent_actions: [{ action_id: id, result: "unknown" }] } }));
  vi.stubGlobal("fetch", fetchMock);
  render(<ActionRecovery id={id} />);
  const reason = await screen.findByLabelText("복구 사유"); const before = fetchMock.mock.calls.length;
  type(reason, "중단된 동작을 확인했습니다"); await enter(reason); expect(fetchMock).toHaveBeenCalledTimes(before + 1);
  await enter(reason); await submit(reason);
  expect(fetchMock).toHaveBeenCalledTimes(before + 1);
});

test("좌표 저장이 JSON이 아닌 답을 받으면 요청 번호를 남기고, 성공이었다면 다시 불러와 확인하게 한다", async () => {
  const fetchMock = vi.fn(); vi.stubGlobal("fetch", fetchMock); const saved = vi.fn(); const reload = vi.fn();
  const place = { id: 7, kind: "ferry_port", source: "komsa", provider_id: "P1", name: "시험항", latitude: 34.5, longitude: 126.5 } as unknown as Place;
  render(<ManualLocationEditor place={place} onSaved={saved} onReload={reload} />);
  const note = screen.getByLabelText("확인 근거"); type(note, "공식 지도와 대조");
  for (const [status, id, text, unsure] of [
    [502, "req-html-1", "좌표를 저장하지 못했습니다.", false],
    [200, "req-html-2", "좌표가 저장됐는지 확인하지 못했습니다. 다시 불러와 확인해 주세요.", true],
  ] as const) {
    fetchMock.mockResolvedValueOnce(new Response("<html></html>", { status, headers: { "x-request-id": id } }));
    await submit(note);
    const message = screen.getByRole("region", { name: "좌표 수동 보정" });
    expect(message.textContent).toContain(text); expect(message.textContent).toContain(id);
    expect(screen.queryByRole("button", { name: "목록 새로 조회" }) !== null).toBe(unsure);
  }
  fireEvent.click(screen.getByRole("button", { name: "목록 새로 조회" })); expect(reload).toHaveBeenCalledOnce();
  expect(saved).not.toHaveBeenCalled();
});
