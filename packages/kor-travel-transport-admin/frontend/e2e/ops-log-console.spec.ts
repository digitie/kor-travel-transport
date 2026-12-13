import { expect, test, type Page } from "@playwright/test";
import { LOOPBACK_HOSTS, shared } from "../playwright.shared";

const origin = new URL(shared.use.baseURL);
if (!LOOPBACK_HOSTS.includes(origin.hostname)) throw new Error("격리 시험은 loopback에서만 실행합니다.");
const id = "12e45678-1234-4234-9234-123456789012";
const trace = "22e45678-1234-4234-9234-123456789012";
const at = "2026-12-14T00:30:00.000Z";
const meta = { request_id: trace, duration_ms: 2, generated_at: at };
const long = "X".repeat(256);
const row = { source: "request", app: "transport", log_id: "r_test", request_id: id,
  at, level: "ERROR", message: "요청 지연 " + long };

async function fixtures(page: Page, allowed = true) {
  const calls: string[] = [];
  await page.context().addCookies([{ name: "kor_travel_transport_admin_session", value: "isolated-e2e",
    url: origin.origin, httpOnly: true, sameSite: "Strict" }]);
  await page.route("**/api/ops/**", route => {
    const url = new URL(route.request().url());
    if (url.pathname === "/api/ops/capabilities") {
      return route.fulfill({ json: { data: { capabilities: allowed ? ["logs"] : ["overview"], topics: [] }, meta } });
    }
    calls.push(url.pathname + url.search);
    if (url.pathname === "/api/ops/logs/console") {
      const next = url.searchParams.get("cursor") === "p2";
      const items = next ? [{ ...row, source: "system", log_id: "l_test", message: "요청 없는 행", request_id: null }] : [row];
      return route.fulfill({ json: { data: { items, first_cursor: "p1" },
        meta: { ...meta, page: { page_size: 9, next_cursor: next ? null : "p2" } } } });
    }
    if (url.pathname === "/api/ops/timeline/" + id) {
      return route.fulfill({ json: { data: { request_id: id, items: [
        { app: "transport", at, kind: "request", ref: id, summary: "GET /test/" + long },
      ] }, meta: { ...meta, sources: [{ name: "transport", status: "ok", checked_at: at }] } } });
    }
    return route.abort();
  });
  return calls;
}

async function fits(page: Page) {
  await expect.poll(() => page.evaluate(() => [document.documentElement,
    ...document.querySelectorAll<HTMLElement>('[data-slot="ops-log-console"],dialog[open]')]
    .every(element => element.scrollWidth <= element.clientWidth + 1))).toBe(true);
}

for (const width of [320, 390, 768, 1099, 1100, 1440]) {
  test("저장 로그 조회와 선택 복귀 " + width + "px", async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const calls = await fixtures(page);
    await page.goto("/ops?view=logs");
    await expect(page.getByRole("heading", { level: 1, name: "교통 - 로그·요청 타임라인" })).toBeVisible();
    await expect(page.getByRole("heading", { level: 2, name: "로그·요청 타임라인" })).toBeVisible();
    const trigger = page.getByRole("button", { name: /요청 지연/ });
    await expect(trigger).toBeVisible();
    const params = new URL(calls[0], origin).searchParams;
    expect(Object.fromEntries(params)).toEqual({ source: "all", minutes: "60", page_size: "9" });
    await fits(page);
    const sheet = page.getByRole("dialog", { name: "선택 로그 상세" });
    if (width <= 1099) {
      expect(calls.filter(url => url.includes("/timeline/"))).toHaveLength(0);
      for (const close of ["escape", "button", "back"]) {
        await trigger.press("Enter");
        await expect(sheet.getByText("선택한 로그")).toBeVisible();
        await expect(sheet.getByText(id, { exact: true }).first()).toBeVisible();
        await fits(page);
        await sheet.getByRole("button", { name: "로그 상세", exact: true }).click();
        await expect(sheet.getByRole("heading", { name: /요청 지연/ })).toBeVisible();
        await fits(page);
        if (close === "escape") await page.keyboard.press("Escape");
        else if (close === "button") await sheet.getByRole("button", { name: "상세 닫기" }).click();
        else await page.goBack();
        await expect(sheet).toHaveCount(0);
        await expect(trigger).toBeFocused();
        await expect(page).toHaveURL(/\/ops\?view=logs$/);
      }
    } else {
      await expect(sheet).toHaveCount(0);
      await expect(page.getByRole("region", { name: "선택 로그" }).getByText("선택한 로그")).toBeVisible();
    }
    const count = calls.filter(path => path.includes("/timeline/")).length;
    await page.getByRole("button", { name: "다음 페이지" }).click();
    const second = page.getByRole("button", { name: /요청 없는 행/ });
    await second.press("Enter");
    await expect(page.getByRole("heading", { name: "요청 없는 행" })).toBeVisible();
    expect(calls.filter(path => path.includes("/timeline/"))).toHaveLength(count);
    if (width <= 1099) await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "이전 페이지" }).click();
    await expect(trigger).toBeVisible();
    expect(calls.some(path => path.includes("cursor=p1"))).toBe(true);
  });
}

test("로그 권한 없는 직접 링크는 목록·타임라인·실시간을 요청하지 않는다", async ({ page }) => {
  const calls = await fixtures(page, false);
  await page.goto("/ops?view=logs&id=" + id);
  await expect(page.getByText("이 운영 화면을 사용할 수 없습니다.")).toBeVisible();
  expect(calls).toEqual([]);
});
