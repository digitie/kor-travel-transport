// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, test, vi } from "vitest";

import { PublicError } from "@/components/public-error";

test("오류 화면은 오류 내용을 보이지 않고 다시 시도와 첫 화면을 준다", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const reset = vi.fn();
  await act(async () => root.render(<PublicError error={new Error("내부 주소 10.0.0.1")} reset={reset} />));
  expect(host.querySelector('[role="alert"] h1')?.textContent).toBe("화면을 표시하지 못했습니다");
  expect(host.textContent).not.toContain("10.0.0.1");
  expect(host.querySelector("a")?.getAttribute("href")).toBe("/");
  await act(async () => host.querySelector("button")!.click());
  expect(reset).toHaveBeenCalledTimes(1);
  await act(async () => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});
