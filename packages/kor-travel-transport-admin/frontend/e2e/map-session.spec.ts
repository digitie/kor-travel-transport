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
