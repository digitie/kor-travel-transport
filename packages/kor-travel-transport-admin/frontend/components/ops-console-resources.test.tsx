// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { OpsResources } from "@kor-travel/ui/ops";

import { AdminShell } from "./admin-shell";
import { OpsConsole } from "./ops-console";

const at = "2026-12-13T07:00:00+09:00";
vi.mock("next/navigation", () => ({ usePathname: () => "/ops", useSearchParams: () => new URLSearchParams("view=resources") }));
const page = <AdminShell><OpsConsole view="resources" id="" liveUrl={null} /></AdminShell>;
const capabilities = (names: string[]) => Response.json({ data: { capabilities: names, topics: [] } });

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("자원 권한이 없으면 직접 접근해도 링크와 자원 요청을 생략한다", async () => {
  const fetchMock = vi.fn().mockResolvedValueOnce(capabilities(["overview"]));
  vi.stubGlobal("fetch", fetchMock);
  render(page);
  await screen.findByText("이 운영 화면을 사용할 수 없습니다.");
  expect(screen.queryByRole("link", { name: "자원·실시간 지표" })).toBeNull();
  expect(fetchMock.mock.calls.map(([url]) => url)).toEqual(["/api/ops/capabilities"]);
});

test("자원 화면은 원천별 상태와 정상 값을 유지하고 조회 실패 후 다시 시도한다", async () => {
  const data: OpsResources = {
    hosts: [{
      host: "odroid", sampled_at: at, cpu_pct: 0, load1: 0, mem_total_bytes: 1024,
      mem_used_bytes: 512, disks: null, psi: null,
    }],
    containers: [], db: null, valkey: null, concurrency: null, run_queue: null,
  };
  const snapshot = () => Response.json({ data, meta: { generated_at: at, sources: [
    { name: "prometheus", status: "stale", reason: "INCOMPLETE_SAMPLES", checked_at: at },
    { name: "postgres", status: "unavailable", reason: "UPSTREAM_UNAVAILABLE", checked_at: at },
  ] } });
  const fetchMock = vi.fn()
    .mockResolvedValueOnce(capabilities(["resources"]))
    .mockResolvedValueOnce(snapshot())
    .mockResolvedValueOnce(Response.json({ code: "OPS_UNAVAILABLE" }, { status: 503 }))
    .mockResolvedValueOnce(snapshot());
  vi.stubGlobal("fetch", fetchMock);
  render(page);

  await screen.findByRole("heading", { name: "odroid" });
  expect(screen.getByRole("heading", { level: 1, name: "교통 - 자원·실시간 지표" })).toBeTruthy();
  const link = screen.getByRole("link", { name: "자원·실시간 지표" });
  expect(link.getAttribute("href")).toBe("/ops?view=resources");
  expect(link.getAttribute("aria-current")).toBe("page");
  expect(screen.getByText(/일부 지표만 수집했습니다/)).toBeTruthy();
  expect(screen.getByText("자원 대기율(PSI) 확인 불가")).toBeTruthy();
  expect(screen.getByText("postgres")).toBeTruthy();
  expect(screen.getByRole("region", { name: "PostgreSQL" }).textContent).toContain("확인 불가");
  expect(screen.queryByRole("heading", { name: "Valkey" })).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "자원 새로고침" }));
  expect((await screen.findByRole("alert")).textContent).toContain("OPS_UNAVAILABLE");
  fireEvent.click(screen.getByRole("button", { name: "다시 시도" }));
  await screen.findByRole("heading", { name: "odroid" });
  expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
    "/api/ops/capabilities", "/api/ops/resources", "/api/ops/resources", "/api/ops/resources",
  ]);
});
