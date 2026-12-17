// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { fireEvent, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { SettingsClient } from "./settings-client";

const keys = [
  { key: "data_go_kr_service_key", label: "공공데이터포털 공통 서비스 키", env_var: "DATA_GO_KR_SERVICE_KEY", source: "env",
    status: { configured: true, hint: "0001" }, updated_at: null, updated_by: null },
  { key: "kex_ex_api_key", label: "한국도로공사 키", env_var: "KEX_EX_API_KEY", source: "none",
    status: { configured: false, hint: null }, updated_at: null, updated_by: null },
];
const events = { items: [{ id: "2", at: "2026-12-17T01:00:00Z", type: "login", outcome: "failure", username: "admin", reason: "invalid_credentials", client: null }], next_before_id: null };

function stubApi(roles: string[]) {
  const calls: { url: string; init?: RequestInit }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, init });
    if (url.startsWith("/api/admin/me")) return Response.json({ actor: "admin", roles: roles.map(key => ({ key, label: key })) });
    if (url.startsWith("/api/admin/auth-events")) return Response.json(events);
    if (init?.method === "PATCH") return Response.json({ provider_keys: keys.map(item => item.key === "kex_ex_api_key" ? { ...item, source: "db", status: { configured: true, hint: "5678" } } : item) });
    return Response.json({ provider_keys: keys });
  }));
  return calls;
}

beforeEach(() => { Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true }); });
afterEach(() => { vi.unstubAllGlobals(); document.body.innerHTML = ""; });

async function mount() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await act(async () => root.render(<SettingsClient />));
  return container;
}

test("로그인 기록·키 상태를 보이고 조회 역할은 키를 바꿀 수 없다", async () => {
  stubApi(["viewer"]);
  const container = await mount();
  await waitFor(() => expect(container.querySelector('[data-slot="auth-event-row"]')).not.toBeNull());
  expect(container.textContent).toContain("invalid_credentials");
  const forms = [...container.querySelectorAll('[data-slot="secret-settings-form"]')];
  expect(forms).toHaveLength(2);
  expect(forms.every(form => form.getAttribute("data-readonly") === "true")).toBe(true);
  expect(container.querySelectorAll('input[type="password"]')).toHaveLength(0);
  expect(container.textContent).toContain("관리자만 변경할 수 있습니다.");
  expect(container.textContent).toContain("DATA_GO_KR_SERVICE_KEY · 환경 변수");
});

test("관리자는 입력한 키만 PATCH로 보낸다", async () => {
  const calls = stubApi(["viewer", "operator", "admin"]);
  const container = await mount();
  await waitFor(() => expect(container.querySelectorAll('input[type="password"]').length).toBe(2));
  const [, highway] = [...container.querySelectorAll<HTMLInputElement>('input[type="password"]')];
  await act(async () => { fireEvent.change(highway, { target: { value: "new-highway-key-5678" } }); });
  const form = container.querySelectorAll('[data-slot="secret-settings-form"]')[1];
  const submit = [...form.querySelectorAll<HTMLButtonElement>("button")].find(button => button.textContent?.includes("저장"))!;
  await act(async () => { fireEvent.click(submit); });
  await waitFor(() => expect(calls.some(call => call.init?.method === "PATCH")).toBe(true));
  const patch = calls.find(call => call.init?.method === "PATCH")!;
  expect(patch.url).toBe("/api/admin/settings");
  expect(JSON.parse(String(patch.init?.body))).toEqual({ provider_keys: { kex_ex_api_key: "new-highway-key-5678" } });
});
