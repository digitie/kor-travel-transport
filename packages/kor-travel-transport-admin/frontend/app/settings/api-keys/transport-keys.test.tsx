// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { TransportKeys } from "./transport-keys";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function mount(role: string) {
  const reads: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    if (url.startsWith("/api/admin/me")) {
      return Response.json({ actor: "tester", roles: [{ key: role, label: role }] });
    }
    reads.push(url);
    return Response.json([]);
  }));
  render(<TransportKeys />);
  return reads;
}

test("관리자는 공용 발급 화면에서 서버와 브라우저 방식을 선택한다", async () => {
  const reads = mount("admin");
  await waitFor(() => expect(reads).toContain("/api/admin/api-keys"));
  fireEvent.click(await screen.findByRole("button", { name: /발급/ }));
  await waitFor(() => expect(document.body.textContent).toContain("브라우저"));
  expect(document.body.textContent).toContain("서버");
});

test("조회 역할에는 키 목록도 요청하지 않는다", async () => {
  const reads = mount("viewer");
  await screen.findByText(/관리자만 외부 API 키/);
  expect(reads).not.toContain("/api/admin/api-keys");
  expect(screen.queryByRole("button", { name: /발급/ })).toBeNull();
});
