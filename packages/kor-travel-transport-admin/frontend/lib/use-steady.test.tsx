// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, expect, test } from "vitest";
import { useSteady } from "./use-steady";

type Input = { live: string } & Parameters<typeof useSteady>[1];
const base: Input = { live: "처음", open: false, turn: 0, hand: 0, scope: "a", loading: false };
let root: ReturnType<typeof createRoot>;
let host: HTMLElement;
beforeEach(() => { host = document.createElement("div"); root = createRoot(host); });
afterEach(async () => { await act(async () => root.unmount()); });
function Probe({ live, ...options }: Input) { return <>{useSteady(live, options)}</>; }
async function show(next: Partial<Input>) {
  await act(async () => root.render(<Probe {...base} {...next} />));
  return host.textContent;
}

test("상세를 보는 동안 고른 때의 목록을 두고, 닫으면 새 목록을 보인다", async () => {
  expect(await show({})).toBe("처음");
  expect(await show({ open: true, turn: 1 })).toBe("처음");
  expect(await show({ open: true, turn: 1, live: "옮긴 뒤" })).toBe("처음");
  expect(await show({ open: true, turn: 2, live: "옮긴 뒤" })).toBe("처음");
  expect(await show({ live: "옮긴 뒤" })).toBe("옮긴 뒤");
});

test("지도를 직접 움직이거나 조건을 바꾸면 놓아주고, 다시 고르면 그때의 목록을 둔다", async () => {
  await show({ open: true, turn: 1 });
  expect(await show({ open: true, turn: 1, hand: 1, live: "둘째" })).toBe("둘째");
  expect(await show({ open: true, turn: 1, hand: 1, live: "셋째" })).toBe("셋째");
  expect(await show({ open: true, turn: 2, hand: 1, live: "셋째" })).toBe("셋째");
  expect(await show({ open: true, turn: 2, hand: 1, live: "넷째" })).toBe("셋째");
  expect(await show({ open: true, turn: 2, hand: 1, scope: "b", live: "다섯째" })).toBe("다섯째");
});

test("새 자료를 받는 중에는 붙들지 않는다", async () => {
  await show({ open: true, turn: 1, loading: true });
  expect(await show({ open: true, turn: 1, live: "도착" })).toBe("도착");
});

test("keep이면 닫은 뒤에도 지도를 움직일 때까지 둔다", async () => {
  await show({ open: true, turn: 1, keep: true });
  expect(await show({ turn: 1, keep: true, live: "닫은 뒤" })).toBe("처음");
  expect(await show({ turn: 1, keep: true, hand: 1, live: "움직인 뒤" })).toBe("움직인 뒤");
});
