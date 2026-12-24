import { randomBytes } from "node:crypto";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { expect, type Page, test } from "@playwright/test";

const password = process.env.E2E_TRANSPORT_UI_PASSWORD;
// 사람이 볼 캡처를 남길 폴더. 없으면 찍지 않는다. 값은 모두 시험용이다.
const shots = process.env.E2E_ACCOUNTS_SHOTS;
async function shoot(page: Page, name: string) {
  if (!shots) return;
  mkdirSync(shots, { recursive: true });
  await page.screenshot({ animations: "disabled", path: join(shots, `accounts-${page.viewportSize()!.width}-${name}.png`) });
}

/** 백엔드가 줄 값만 모의한다. 로그인, 계정, 비밀번호는 진짜 서버가 처리한다. */
async function mock(page: Page, actor: string, roles: string[]) {
  await page.route("**/api/{admin,ops,transport,release}/**", route => route.fulfill({ status: 503, json: {} }));
  await page.route("**/api/admin/me", route => route.fulfill({ json: { actor, roles: roles.map(key => ({ key, label: key })) } }));
  await page.route("**/api/admin/settings", route => route.fulfill({ json: { writable: true, provider_keys: [
    { key: "kex_ex_api_key", label: "한국도로공사 키", env_var: "KEX_EX_API_KEY", source: "none",
      status: { configured: false, hint: null }, updated_at: null, updated_by: null },
  ] } }));
  await page.route("**/api/admin/auth-events*", route => route.fulfill({ json: { items: [], next_before_id: null } }));
}

async function signIn(page: Page, username: string, value: string, next: string) {
  await page.goto(`/login?next=${encodeURIComponent(next)}`);
  await page.locator("[data-slot=login-username]").fill(username);
  await page.locator("[data-slot=login-password]").fill(value);
  await page.getByRole("button", { name: "로그인", exact: true }).click();
}

for (const [width, height] of [[1440, 1000], [390, 844]] as const) {
  test(`계정을 더하고 임시 비밀번호로 로그인해 새 비밀번호를 정한다 (${width}px)`, async ({ page, browser }) => {
    test.skip(!password, "E2E_TRANSPORT_UI_PASSWORD가 필요합니다.");
    const username = `reviewer-${width}-${randomBytes(3).toString("hex")}`;
    await page.setViewportSize({ width, height });
    await mock(page, "admin", ["admin", "operator"]);
    await signIn(page, "admin", password!, "/settings/credentials");
    const accounts = page.locator("[data-slot=admin-accounts]");
    await expect(accounts.getByRole("list", { name: "관리자 계정 목록" })).toContainText("admin");
    await shoot(page, "1-list");

    await accounts.getByRole("button", { name: "계정 추가" }).click();
    const create = page.getByRole("dialog", { name: "계정 추가" });
    await create.getByLabel("아이디").fill(username);
    await expect(create.getByRole("checkbox", { name: "운영자" })).toBeChecked();
    await expect(create).toContainText("조회, 수집과 작업 실행");
    await shoot(page, "2-create");
    await create.getByLabel("내 비밀번호").fill(password!);
    await create.getByRole("button", { name: "계정 추가" }).click();
    const issued = page.getByRole("dialog", { name: `${username}의 임시 비밀번호` });
    const temporary = await issued.getByLabel("임시 비밀번호", { exact: true }).inputValue();
    // 다른 창에 다녀와 권한을 다시 읽어도 임시 비밀번호가 남아 있어야 한다.
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
    await expect(issued.getByLabel("임시 비밀번호", { exact: true })).toHaveValue(temporary);
    await issued.getByRole("button", { name: "전달했습니다" }).click();
    await expect(accounts).toContainText("비밀번호 변경 대기");
    await shoot(page, "3-added");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);

    const other = await browser.newContext({ viewport: { width, height }, baseURL: new URL(page.url()).origin });
    try {
      const second = await other.newPage();
      await mock(second, username, ["operator"]);
      await signIn(second, username, temporary, "/settings");
      await expect(second.getByRole("heading", { name: "새 비밀번호를 정하세요" })).toBeVisible();
      await shoot(second, "4-first-password");
      await second.goto("/settings");
      await expect(second).toHaveURL(/\/password$/);
      const next = randomBytes(12).toString("hex");
      await second.getByLabel("임시 비밀번호", { exact: true }).fill(temporary);
      await second.getByLabel("새 비밀번호", { exact: true }).fill(next);
      await second.getByLabel("새 비밀번호 확인", { exact: true }).fill(next);
      await second.locator("[data-slot=admin-first-password] button[type=submit]").click();
      await expect(second).toHaveURL(/\/$/);

      await second.goto("/settings/credentials");
      await expect(second.getByRole("heading", { name: "내 비밀번호" })).toBeVisible();
      await expect(second.getByText("관리자만 변경할 수 있습니다.")).toBeVisible();
      await expect(second.locator("[data-slot=admin-accounts]")).toHaveCount(0);
      await shoot(second, "5-operator");
      await second.goto("/settings/audit");
      await expect(second.getByText("로그인 기록은 관리자만 볼 수 있습니다.")).toBeVisible();

      await accounts.getByRole("button", { name: `${username} 관리` }).click();
      await page.getByRole("dialog", { name: username }).getByRole("button", { name: "사용 중지" }).click();
      const confirm = page.getByRole("dialog", { name: `${username} 계정을 사용 중지할까요?` });
      await shoot(page, "6-disable");
      await confirm.getByLabel("내 비밀번호").fill(password!);
      await confirm.getByRole("button", { name: "사용 중지" }).click();
      await expect(confirm).toHaveCount(0);
      await second.goto("/settings");
      await expect(second).toHaveURL(/\/login/);
    } finally {
      await other.close();
    }
  });
}
