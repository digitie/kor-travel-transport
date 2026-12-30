import { test, expect } from "@playwright/test";
import { installParkingFixture } from "./parking-layout-fixture";

for (const path of ["/", "/history?airport_code=GMP", "/analytics", "/fees?share=1"]) {
  test("비로그인 직접 접근 " + path, async ({ page }) => {
    const data: string[] = [];
    await page.route("**/api/**", route => {
      data.push(route.request().url());
      return route.abort();
    });
    await page.goto(path);
    await expect(page.getByRole("button", { name: "Google로 로그인" })).toBeVisible();
    await expect(page.getByRole("checkbox", { name: "로그인 유지" })).toBeChecked();
    await expect(page.locator("#parking-content")).toHaveCount(0);
    expect(data).toEqual([]);
  });
}

test("교환 후 브라우저 세션이 없으면 대시보드를 열지 않는다", async ({ page }) => {
  let exchanges = 0;
  await page.addInitScript(() => sessionStorage.setItem("kt-parking-login", JSON.stringify({
    saved: Date.now(), verifier: "a".repeat(43), pathname: "/fees", search: "",
  })));
  await page.route("**/map-auth/parking/exchange", route => {
    exchanges++;
    return route.fulfill({ json: { authenticated: true, remember_me: true } });
  });
  await page.goto("/#map_code=" + "b".repeat(43));
  await expect(page.getByRole("button", { name: "Google로 로그인" })).toBeVisible();
  expect(exchanges).toBe(1);
  expect(new URL(page.url()).hash).toBe("");
  expect(await page.evaluate(() => sessionStorage.getItem("kt-parking-login"))).toBeNull();
});

test("로그아웃 시 조회 화면을 닫는다", async ({ page }) => {
  await installParkingFixture(page);
  await page.route("**/map-auth/parking/logout", route => route.fulfill({ status: 204 }));
  await page.goto("/fees");
  await page.getByRole("button", { name: "로그아웃" }).click();
  await expect(page.getByRole("button", { name: "Google로 로그인" })).toBeVisible();
  await expect(page.locator("#parking-content")).toHaveCount(0);
});

test("세션 만료 후 공유 링크로 연 조회 화면도 닫는다", async ({ page }) => {
  await installParkingFixture(page);
  await page.route("**/api/backend/v1/dashboard/bootstrap*", route => route.fulfill({ status: 401 }));
  await page.goto("/history?airport_code=GMP");
  await expect(page.getByRole("button", { name: "Google로 로그인" })).toBeVisible();
  await expect(page.locator("#parking-content")).toHaveCount(0);
});

test("공유 화면 복귀는 교환과 쿠키 세션 확인 뒤에만 진행한다", async ({ page }) => {
  await installParkingFixture(page);
  await page.addInitScript(() => {
    if (location.hash.startsWith("#map_code=")) {
      sessionStorage.setItem("kt-parking-login", JSON.stringify({
        saved: Date.now(), verifier: "a".repeat(43), pathname: "/fees", search: "?airport_code=GMP",
      }));
    }
  });
  const actions: string[] = [];
  await page.route("**/map-auth/parking/*", route => {
    const action = new URL(route.request().url()).pathname.split("/").at(-1)!;
    actions.push(action);
    return route.fulfill({ json: { authenticated: true, remember_me: false } });
  });
  await page.goto("/#map_code=" + "b".repeat(43));
  await expect(page).toHaveURL(/\/fees\?airport_code=GMP$/);
  await expect(page.getByRole("button", { name: "로그아웃" })).toBeVisible();
  expect(actions).toEqual(["exchange", "session", "session"]);
});

test("저장 정보가 깨진 콜백은 코드를 교환하지 않는다", async ({ page }) => {
  let exchanges = 0;
  await page.route("**/map-auth/parking/exchange", route => {
    exchanges++;
    return route.abort();
  });
  for (const saved of ["{", "null", '{"verifier":42}']) {
    await page.goto("/fees");
    await page.evaluate(value => sessionStorage.setItem("kt-parking-login", value), saved);
    await page.goto("/#map_code=" + "b".repeat(43));
    await expect(page.getByRole("button", { name: "Google로 로그인" })).toBeVisible();
    await expect(page).not.toHaveURL(/#map_code/);
    expect(await page.evaluate(() => sessionStorage.getItem("kt-parking-login"))).toBeNull();
  }
  expect(exchanges).toBe(0);
});

test("다른 탭의 로그아웃 알림을 받으면 주차 화면을 닫는다", async ({ page }) => {
  await installParkingFixture(page);
  await page.goto("/fees");
  await expect(page.getByRole("button", { name: "로그아웃" })).toBeVisible();
  await page.evaluate(() => {
    const peer = new BroadcastChannel("kt-map-parking");
    peer.postMessage("logout");
    peer.close();
  });
  await expect(page.getByRole("button", { name: "Google로 로그인" })).toBeVisible();
  await expect(page.locator("#parking-content")).toHaveCount(0);
});
