import { expect, test } from "@playwright/test";
import { evServer } from "../playwright.shared";

const client = process.env.E2E_PUBLIC_FUEL === "true" ? "fuel" : "ev";
if (client === "ev" && evServer) test.use({ baseURL: evServer.origin });
test.skip(client === "ev" && !evServer && process.env.E2E_PUBLIC_EV !== "true", "격리 지도 로그인");

test("링크를 열면 먼저 Google로 로그인하고 로그인 유지를 선택한다", async ({page}) => {
  const data: string[] = [];
  await page.route("**/api/public/**", route => { data.push(route.request().method()); return route.abort(); });
  await page.route("**/map-auth/*/session", route => route.fulfill({ status: 401 }));
  await page.route("**/map-auth/*/start", route => route.fulfill({ json: { authorize_url: "https://accounts.google.com/o/oauth2/v2/auth" } }));
  await page.route("https://accounts.google.com/**", route => route.fulfill({ body: "offline fixture" }));
  await page.goto(client === "ev" ? "/?station=A01" : "/statistics?product=B027");
  const remember = page.getByRole("checkbox", { name: "로그인 유지" });
  await expect(remember).toBeChecked();
  await expect(page.locator("canvas")).toHaveCount(0);
  expect(data).toHaveLength(0);
  await remember.click();
  const pending = page.waitForRequest("**/map-auth/" + client + "/start");
  await page.getByRole("button", {name:"Google로 로그인"}).click();
  const body = (await pending).postDataJSON();
  expect(body).toEqual({ remember_me:false, code_challenge: expect.stringMatching(/^[A-Za-z0-9_-]{43}$/) });
  await expect(page).toHaveURL(/^https:\/\/accounts\.google\.com\//);
});

test("인증 안 된 지도 API는 데이터를 내리지 않는다", async ({request}) => {
  const path = client === "ev" ? "/api/public/ev/stations/A01" : "/api/public/fuel/places";
  expect((await request.get(path)).status()).toBe(401);
});

for (const remember of [true, false]) {
  test(`로그인 뒤 원래 주소 복귀·새로고침·다른 탭 로그아웃 (유지 ${remember})`, async ({ page, context }) => {
    const path = client === "ev" ? "/?station=A01" : "/?product=B027";
    const auth = "**/map-auth/" + client + "/";
    let authenticated = false;
    let exchanges = 0;
    let pending = "";
    const login = page.getByRole("button", { name: "Google로 로그인" });
    const logout = page.getByRole("button", { name: "로그아웃", exact: true });
    await context.route("**/api/public/**", route => route.fulfill({ status: 503, json: {} }));
    await context.route(auth + "session", route => authenticated
      ? route.fulfill({ json: { authenticated, remember_me: remember } })
      : route.fulfill({ status: 401 }));
    await context.route(auth + "start", route => {
      const body = route.request().postDataJSON();
      expect(body.remember_me).toBe(remember);
      pending = body.code_challenge;
      return route.fulfill({ json: { authorize_url: "https://accounts.google.com/o/oauth2/v2/auth" } });
    });
    await context.route("https://accounts.google.com/**", route => route.fulfill({ body: "인증 화면 대역" }));
    await context.route(auth + "exchange", async route => {
      const { createHash } = await import("node:crypto");
      const { code, code_verifier: verifier } = route.request().postDataJSON();
      expect(code).toBe("offline-fixture");
      expect(createHash("sha256").update(verifier).digest("base64url")).toBe(pending);
      authenticated = true;
      exchanges++;
      return route.fulfill({ json: { authenticated, remember_me: remember } });
    });
    await context.route(auth + "logout", route => {
      authenticated = false;
      return route.fulfill({ status: 204 });
    });
    await page.goto(path);
    const origin = new URL(page.url()).origin;
    await expect(login).toBeVisible();
    if (!remember) await page.getByRole("checkbox", { name: "로그인 유지" }).click();
    await login.click();
    await expect(page).toHaveURL(/^https:\/\/accounts\.google\.com\//);
    await page.goto(origin + "/#map_code=offline-fixture");
    await expect(page).toHaveURL(origin + path);
    await expect(logout).toBeVisible();
    expect(await page.evaluate(key => sessionStorage.getItem(key), "kt-map-login-" + client)).toBeNull();
    await page.reload();
    await expect(logout).toBeVisible();
    expect(exchanges).toBe(1);
    const other = await context.newPage();
    await other.goto(origin + "/");
    await expect(other.getByRole("button", { name: "로그아웃", exact: true })).toBeVisible();
    await logout.click();
    await expect(login).toBeVisible();
    await expect(other.getByRole("button", { name: "Google로 로그인" })).toBeVisible();
    await expect(other.locator("canvas")).toHaveCount(0);
    await other.close();
  });
}

test("거부되거나 저장 정보가 깨진 콜백으로는 지도가 열리지 않는다", async ({ page }) => {
  const requests: string[] = [];
  await page.route("**/map-auth/**", route => {
    requests.push(route.request().url());
    return route.fulfill({ status: 401 });
  });
  await page.addInitScript(key => sessionStorage.setItem(key, "{"), "kt-map-login-" + client);
  for (const hash of ["map_error=denied", "map_code=broken"]) {
    await page.goto("/#" + hash);
    await expect(page.getByRole("button", { name: "Google로 로그인" })).toBeVisible();
    await expect(page).not.toHaveURL(/#map_/);
    await expect(page.locator("canvas")).toHaveCount(0);
    await page.goto("about:blank");
  }
  expect(requests).toHaveLength(0);
});
