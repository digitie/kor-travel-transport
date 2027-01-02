import { expect, test, type Locator, type Page } from "@playwright/test";
import { evServer } from "../playwright.shared";
import { isolatePublicFuel } from "./public-fuel-isolation";

/** 내 차(현대자동차 블루링크). 서버 응답은 모두 가짜다. 뒤로 가기 표는 docs/design/back-navigation.md다. */
const fuel = process.env.E2E_PUBLIC_FUEL === "true";
if (!fuel && evServer) test.use({ baseURL: evServer.origin });
test.skip(!fuel && !evServer && process.env.E2E_PUBLIC_EV !== "true", "공개 지도 격리 서버 전용");

const kst = (days: number, clock: string) => {
  const date = new Date(Date.now() + 9 * 3_600_000 - days * 86_400_000).toISOString().slice(0, 10);
  return new Date(`${date}T${clock}:00+09:00`).toISOString();
};
const empty = { odometer_km: null, odometer_at: null, battery_percent: null, battery_at: null, plug: null, charging: null, charge_at: null, warnings: null, warnings_unknown: true, failed: [] as string[], range_km: null, range_at: null, fuel: null };
// 한국 시각 자정 직후에도 "오늘"이 앞날이 되지 않게 0시로 둔다.
const electric = { ...empty, id: "00000000-0000-4000-8000-000000000001", name: "하늘 차", kind: "ev", primary: !fuel, range_km: 168, range_at: kst(0, "00:00"), battery_percent: 42, battery_at: kst(0, "00:00"), plug: "none", charging: false, charge_at: kst(1, "19:40"), warnings: [], warnings_unknown: false };
const gas = { ...empty, id: "00000000-0000-4000-8000-000000000002", name: "초록 차", kind: "gasoline", primary: fuel, fuel: "D047", range_km: 312, range_at: kst(1, "19:40"), odometer_km: 24180, odometer_at: kst(1, "19:40") };
type Car = { id: string; name: string; primary: boolean; fuel: string | null } & Record<string, unknown>;
type State = { state: string; notice: string | null; listed: boolean; reading: boolean; cars: Car[] };
const connected = (...cars: Car[]): State => ({ state: "connected", notice: null, listed: true, reading: false, cars });
const none: State = { state: "none", notice: null, listed: false, reading: false, cars: [] };

const station = { station_id: "A01", name: "가온 공영주차장", address: "서울 중구 시험로 5", longitude: 126.9775, latitude: 37.5672, speed: "rapid", max_kw: 200, available: 2, total: 5 };
async function open(page: Page, initial: State | null, { width = 390, path = "/" } = {}) {
  const calls: string[] = [];
  let state = initial;
  await page.setViewportSize({ width, height: width < 700 ? 844 : 900 });
  await isolatePublicFuel(page);
  await page.route("**/map-auth/ev/session", route => route.fulfill({ json: { authenticated: true, remember_me: true } }));
  await page.route("**/api/public/ev/**", route => {
    const name = new URL(route.request().url()).pathname.replace("/api/public/ev/", "");
    const common = { generation: "a".repeat(64), collected_at: new Date().toISOString(), status_received_at: new Date().toISOString() };
    return route.fulfill({ json: name === "map" ? { ...common, counts: { stations: 1, chargers: 5, available: 2 }, clusters: [], items: [station], nearest: [station] }
      : { ...common, item: { ...station, provider_id: "A01", operator: "시험충전", hours: null, chargers: [{ id: "01", kind: "04", kw: 200, status: "2", updated: null, speed: "rapid", kind_name: "DC콤보", status_name: "충전 대기" }] } } });
  });
  await page.route("**/api/public/fuel/places?*", route => route.fulfill({ json: { items: [], total: 0, clustered: false, available_sources: ["opinet_browser"], clusters: [], fuel_statistics: [], fuel_prices_stale: false } }));
  await page.route(url => url.pathname.startsWith("/api/my-car"), route => {
    const method = route.request().method(), name = new URL(route.request().url()).pathname.replace("/api/my-car", "");
    calls.push(`${method} ${name}`);
    if (!state) return route.fulfill({ status: 404 });
    if (name === "/connect") return route.fulfill({ json: { authorize_url: "https://login.example.test/authorize" } });
    if (name === "/finish") { state = connected(electric, gas); return route.fulfill({ json: { ...state, previous_revoked: true } }); }
    if (method === "DELETE") { state = none; return route.fulfill({ json: { revoked: true } }); }
    if (name === "/refresh" && calls.filter(item => item === "POST /refresh").length > 1) return route.fulfill({ status: 429, headers: { "retry-after": "60" } });
    if (method === "PATCH") {
      const id = name.replace("/cars/", ""), body = route.request().postDataJSON() as { primary?: true; fuel?: string | null };
      state = { ...state, cars: state.cars.map(car => ({ ...car, ...(body.primary ? { primary: car.id === id } : {}), ...(car.id === id && "fuel" in body ? { fuel: body.fuel ?? null } : {}) })) };
    }
    return route.fulfill({ json: state });
  });
  await page.goto(path);
  if (path === "about:blank") return calls;
  await expect(page.getByRole("button", { name: "로그아웃", exact: true, includeHidden: true })).toBeVisible();
  return calls;
}
const entry = (page: Page) => page.locator(":is(.my-car-chip, .my-car-side):visible");
const sheet = (page: Page) => page.getByRole("dialog", { name: "내 차", exact: true });
const card = (page: Page, name: string) => sheet(page).getByRole("region", { name });

test("꺼져 있거나 허용한 계정이 아니면 아무 표시도 없다", async ({ page }) => {
  const calls = await open(page, null);
  await expect.poll(() => calls).toEqual(["GET "]);
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(page.getByText("내 차")).toHaveCount(0);
    await expect(page.locator('[class*="my-car"]')).toHaveCount(0);
  }
});

for (const width of [390, 1440]) {
  test(`${width}px: 단추 하나로 창을 열고 뒤로 가기·X·Escape로 창만 닫는다`, async ({ page }) => {
    await page.goto("about:blank");
    const calls = await open(page, connected(electric, gas), { width });
    await expect(entry(page)).toHaveCount(1);
    await expect(entry(page)).toContainText(width < 700 ? fuel ? "내 차 312km" : "내 차 42%" : fuel ? "주행 가능 312km" : "42%, 주행 가능 168km");
    if (width > 700) await expect(entry(page)).toContainText(fuel ? "초록 차, 어제 19:40 기준" : "하늘 차, 오늘 00:00 기준");
    for (const close of ["back", "x", "escape"] as const) {
      await entry(page).click();
      await expect(sheet(page)).toBeVisible();
      if (close === "back") await page.goBack();
      else if (close === "x") await sheet(page).getByRole("button", { name: "내 차 닫기" }).click();
      else await page.keyboard.press("Escape");
      await expect(sheet(page)).toHaveCount(0);
      await expect(entry(page)).toBeFocused();
    }
    // 연결 끊기 확인은 뒤로 가기에 먼저 닫히고 내 차 창은 남는다.
    await entry(page).click();
    await sheet(page).getByRole("button", { name: "연결 끊기" }).click();
    const ask = page.getByRole("alertdialog", { name: "연결을 끊을까요?" });
    await expect(ask).toBeVisible();
    await page.goBack();
    await expect(ask).toHaveCount(0);
    await expect(sheet(page)).toBeVisible();
    await page.goBack();
    await expect(sheet(page)).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    expect(calls).toEqual(["GET "]);
    // 닫은 창이 기록을 남기지 않아 다음 뒤로 가기는 페이지를 나간다.
    await page.goBack();
    await expect(page).toHaveURL("about:blank");
  });
}

test("차의 값과 기준 시각을 보이고 대표 차·기름 종류를 바꾸고 끊는다", async ({ page }) => {
  const calls = await open(page, connected(electric, gas));
  await entry(page).click();
  const sky = card(page, "하늘 차"), green = card(page, "초록 차");
  await expect(sky).toContainText("168km주행 가능 거리, 오늘 00:00 기준");
  await expect(sky).toContainText("배터리 42%");
  await expect(sky).toContainText("충전충전기 연결 안 됨어제 19:40 기준");
  await expect(sky).toContainText("경고등없음");
  await expect(sky.getByRole("combobox")).toHaveCount(0);
  await expect(green).toContainText("경고등확인 안 됨");
  await expect(green).toContainText("누적 주행 거리24,180km");
  const other = fuel ? sky : green;
  await expect(other.getByText("대표 차", { exact: true })).toHaveCount(0);
  await other.getByRole("button", { name: /대표 차로/ }).click();
  await expect(other.getByText("대표 차", { exact: true })).toBeVisible();
  await green.getByRole("combobox", { name: "기름 종류" }).selectOption({ label: "고급유" });
  await expect(green.getByRole("combobox", { name: "기름 종류" })).toHaveValue("B034");
  await sheet(page).getByRole("button", { name: "다시 읽기" }).click();
  await expect.poll(() => calls.includes("POST /refresh")).toBe(true);
  await expect(sheet(page).getByRole("button", { name: "다시 읽기" })).not.toHaveAttribute("aria-busy");
  await sheet(page).getByRole("button", { name: "다시 읽기" }).click();
  await expect(sheet(page).getByRole("status")).toHaveText("방금 읽었습니다. 잠시 뒤 다시 읽어 주세요.");
  // 다른 화면이 방금 읽었을 수 있어 저장한 값으로 맞춘 뒤 알린다.
  expect(calls.slice(-2)).toEqual(["POST /refresh", "GET "]);
  await sheet(page).getByRole("button", { name: "연결 끊기" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "연결 끊기" }).click();
  await expect(sheet(page).getByRole("heading", { name: "블루링크에 등록한 차를 연결하세요" })).toBeVisible();
  await expect(sheet(page)).not.toContainText("하늘 차");
  expect(calls.at(-1)).toBe("DELETE ");
});

test("값이 없거나 연결이 끊긴 때를 알린다", async ({ page }) => {
  await open(page, { ...connected({ ...gas, range_km: null, range_at: null }), state: "expired" });
  await expect(entry(page)).toHaveText("내 차 연결 끊김");
  await entry(page).click();
  await expect(sheet(page)).toContainText("연결이 끊겼습니다");
  await expect(sheet(page).getByRole("button", { name: "다시 연결" })).toBeVisible();
  await expect(card(page, "초록 차")).toContainText("주행 가능 거리 없음");
  await expect(card(page, "초록 차")).toContainText("차를 한 번 운행한 뒤 다시 읽어 주세요.");
});

test("연결하고 돌아오면 주소에서 값을 지우고 창을 연다", async ({ page }) => {
  await page.route("https://login.example.test/**", route => route.fulfill({ body: "로그인 대역" }));
  const calls = await open(page, none);
  await page.route("https://login.example.test/**", route => route.fulfill({ body: "로그인 대역" }));
  await expect(entry(page)).toHaveText("내 차 연결");
  await entry(page).click();
  await expect(sheet(page)).toContainText("차의 위치와 운행 기록");
  const home = new URL(page.url()).origin;
  await sheet(page).getByRole("button", { name: "현대자동차 계정으로 연결" }).click();
  await expect(page).toHaveURL("https://login.example.test/authorize");
  await page.goto(home + "/#car_code=" + "c".repeat(43));
  await expect(card(page, "하늘 차")).toBeVisible();
  expect(page.url()).not.toContain("car_code");
  expect(calls.filter(item => item === "POST /finish")).toHaveLength(1);
  await page.goBack();
  await expect(sheet(page)).toHaveCount(0);
  await expect(entry(page)).toBeVisible();
});

test("보던 중에 로그아웃하거나 허용에서 빠지면 차 정보를 바로 치운다", async ({ page }) => {
  await open(page, connected(electric, gas));
  await entry(page).click();
  await expect(card(page, "초록 차")).toBeVisible();
  await page.route("**/api/my-car/**", route => route.fulfill({ status: 404 }));
  await sheet(page).getByRole("button", { name: "다시 읽기" }).click();
  await expect(sheet(page)).toHaveCount(0);
  await expect(entry(page)).toHaveCount(0);
  await expect(page.getByText("초록 차")).toHaveCount(0);
});

test("다른 탭에서 계정을 바꾸고 돌아오면 앞 사람의 차가 남지 않는다", async ({ page }) => {
  await open(page, connected(electric, gas));
  await expect(entry(page)).toHaveText(fuel ? "내 차 312km" : "내 차 42%");
  const back = () => page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await page.route(url => url.pathname === "/api/my-car", route => route.fulfill({ json: none }));
  await back();
  await expect(entry(page)).toHaveText("내 차 연결");
  await page.route(url => url.pathname === "/api/my-car", route => route.fulfill({ status: 503 }));
  await back();
  await expect(entry(page)).toHaveText("내 차 연결");
  await page.route(url => url.pathname === "/api/my-car", route => route.fulfill({ status: 404 }));
  await back();
  await expect(entry(page)).toHaveCount(0);
});

for (const [name, now, shown] of [["쓸 수 없는 계정이 된", null, 0], ["계정을 바꾼", none, 1]] as const) {
  test(`${name} 뒤에 늦게 온 답이 앞 사람의 차를 다시 띄우지 않는다`, async ({ page }) => {
    await open(page, connected(electric, gas));
    await entry(page).click();
    let answer = () => {};
    const held = new Promise<void>(done => { answer = done; });
    await page.route("**/api/my-car/refresh", async route => { await held; await route.fulfill({ json: connected(electric, gas) }); });
    await sheet(page).getByRole("button", { name: "다시 읽기" }).click();
    let reads = 0;
    await page.route(url => url.pathname === "/api/my-car", route => { reads += 1; return route.fulfill(now ? { json: now } : { status: 404 }); });
    await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await expect(page.getByText("초록 차")).toHaveCount(0);
    answer();
    // 늦은 답을 버리고 지금 계정으로 다시 읽는다.
    await expect.poll(() => reads).toBe(2);
    await expect(sheet(page)).toHaveCount(shown);
    await expect(page.getByText("초록 차")).toHaveCount(0);
  });
}

test("연결을 끊은 뒤에 늦게 온 조회가 차를 다시 띄우지 않는다", async ({ page }) => {
  await open(page, connected(electric, gas));
  await entry(page).click();
  let answer = () => {}, reads = 0;
  const held = new Promise<void>(done => { answer = done; });
  await page.route(url => url.pathname === "/api/my-car", async route => {
    if (route.request().method() !== "GET") return route.fallback();
    reads += 1;
    if (reads > 1) return route.fulfill({ json: none });
    await held;
    await route.fulfill({ json: connected(electric, gas) });
  });
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect.poll(() => reads).toBe(1);
  await sheet(page).getByRole("button", { name: "연결 끊기" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "연결 끊기" }).click();
  await expect(page.getByText("초록 차")).toHaveCount(0);
  answer();
  await expect.poll(() => reads).toBe(2);
  await expect(sheet(page).getByRole("heading", { name: "블루링크에 등록한 차를 연결하세요" })).toBeVisible();
  await expect(page.getByText("초록 차")).toHaveCount(0);
});

test("개발자 콘솔에 등록하지 않은 차는 잠시 뒤 다시 하라고 하지 않는다", async ({ page }) => {
  const unregistered = { ...(fuel ? gas : electric), range_km: null, range_at: null, battery_percent: null, battery_at: null, odometer_km: null, odometer_at: null, failed: ["range", "unregistered"] };
  await open(page, { ...connected(unregistered), notice: "read_failed" });
  await entry(page).click();
  await expect(sheet(page).getByRole("status")).toHaveText("현대자동차 개발자 콘솔에 등록하지 않은 차입니다. 콘솔에 등록한 뒤 다시 읽어 주세요.");
  await expect(sheet(page)).not.toContainText("잠시 뒤");
});

test("읽지 못한 값은 없는 값과 다르게 알린다", async ({ page }) => {
  const gasOnly = { ...gas, range_km: null, range_at: null, failed: ["range"] };
  await open(page, { ...connected(electric, gasOnly), notice: "read_failed" }, { width: 1440 });
  if (fuel) await expect(entry(page)).toContainText("주행 가능 거리를 읽지 못했습니다");
  await entry(page).click();
  await expect(sheet(page).getByRole("status")).toHaveText("초록 차의 일부 값을 읽지 못했습니다. 잠시 뒤 다시 읽어 주세요.");
  await expect(card(page, "초록 차")).toContainText("주행 가능 거리를 읽지 못했습니다");
  await expect(sheet(page)).not.toContainText("마지막 값");
  await expect(sheet(page)).not.toContainText("주행 가능 거리 없음");
  await expect(sheet(page)).not.toContainText("운행한 뒤");
  await page.route("**/api/my-car/refresh", route => route.fulfill({ json: { ...connected({ ...electric, battery_percent: null, battery_at: null, failed: ["battery"] }, gas), notice: "read_failed" } }));
  await sheet(page).getByRole("button", { name: "다시 읽기" }).click();
  await expect(sheet(page).getByRole("status")).toHaveText("하늘 차의 일부 값을 읽지 못했습니다. 잠시 뒤 다시 읽어 주세요.");
  await expect(card(page, "하늘 차")).toContainText("배터리 읽지 못함");
  await page.goBack();
  if (!fuel) await expect(entry(page)).toContainText("배터리를 읽지 못했습니다하늘 차, 주행 가능 168km, 오늘 00:00 기준");
});

test("다시 읽기가 길어지면 읽는 중임을 알리고 끝나면 새 값을 보인다", async ({ page }) => {
  await page.clock.install();
  await open(page, { ...connected(electric, gas), reading: true });
  await entry(page).click();
  await expect(sheet(page).getByRole("status")).toHaveText("새 값을 읽는 중입니다. 끝나면 바로 보여 드립니다.");
  await expect(card(page, "초록 차")).toContainText("312km");
  await page.route(url => url.pathname === "/api/my-car", route => route.fulfill({ json: connected(electric, { ...gas, range_km: 48 }) }));
  await page.clock.runFor(5_000);
  await expect(card(page, "초록 차")).toContainText("48km");
  await expect(sheet(page).getByRole("status")).toBeEmpty();
});

test("다시 연결할 때 앞 연결의 해지를 확인하지 못했으면 알린다", async ({ page }) => {
  await open(page, none, { path: "about:blank" });
  await page.route("**/api/my-car/finish", route => route.fulfill({ json: { ...connected(electric, gas), previous_revoked: false } }));
  await page.goto("/#car_code=" + "c".repeat(43));
  await expect(sheet(page).getByRole("status")).toContainText("앞 연결은 현대자동차 쪽 해지를 확인하지 못했습니다.");
  await expect(card(page, "하늘 차")).toBeVisible();
});

test("현대자동차 쪽 해지를 확인하지 못했으면 알린다", async ({ page }) => {
  await open(page, connected(electric, gas));
  await page.route(url => url.pathname === "/api/my-car", route => route.fulfill({ json: { revoked: false } }));
  await entry(page).click();
  await sheet(page).getByRole("button", { name: "연결 끊기" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "연결 끊기" }).click();
  await expect(sheet(page).getByRole("status")).toContainText("현대자동차 쪽 해지는 확인하지 못했습니다.");
  await expect(sheet(page)).not.toContainText("초록 차");
});

test("첫 읽기가 길어지거나 실패하면 차가 없다고 하지 않는다", async ({ page }) => {
  await page.clock.install();
  await open(page, { ...connected(), listed: false, reading: true });
  const answer = (json: State | null) => page.route(url => url.pathname === "/api/my-car", route => route.fulfill(json ? { json } : { status: 503 }));
  const status = sheet(page).getByRole("status"), nothing = sheet(page).getByText("블루링크에 등록한 차가 없습니다.");
  await entry(page).click();
  await expect(status).toHaveText("차 정보를 읽는 중입니다.");
  await expect(nothing).toHaveCount(0);
  await answer({ ...connected(), listed: false, notice: "read_failed" });
  await page.clock.runFor(5_000);
  await expect(status).toHaveText("아직 차 정보를 읽지 못했습니다. 잠시 뒤 다시 읽어 주세요.");
  await expect(nothing).toHaveCount(0);
  await answer(connected());
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(nothing).toBeVisible();
  await expect(status).toBeEmpty();
});

test("첫 읽기가 잠시 안 되면 화면으로 돌아올 때 다시 읽는다", async ({ page }) => {
  const calls = await open(page, connected(electric, gas), { path: "about:blank" });
  await page.route(url => url.pathname === "/api/my-car", route => route.fulfill({ status: 503 }), { times: 1 });
  await page.goto("/");
  await expect(page.getByRole("button", { name: "로그아웃", exact: true, includeHidden: true })).toBeVisible();
  await expect(entry(page)).toHaveCount(0);
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(entry(page)).toBeVisible();
  expect(calls).toEqual(["GET "]);
});

test("정보 제공에 동의하지 않았으면 안내만 보인다", async ({ page }) => {
  await open(page, { state: "connected", notice: "consent", listed: false, reading: false, cars: [] });
  await entry(page).click();
  await expect(sheet(page).getByRole("status")).toHaveText("현대자동차에서 차 정보 제공에 동의해야 값을 볼 수 있습니다.");
  await expect(sheet(page).getByText("블루링크에 등록한 차가 없습니다.")).toHaveCount(0);
});

for (const how of ["마우스", "손가락", "키보드"] as const) test.describe(how, () => {
  test.use({ hasTouch: how === "손가락" });
  const press = async (page: Page, target: Locator) => {
    if (how === "손가락") await target.tap();
    else if (how === "마우스") await target.click();
    else { await target.focus(); await page.keyboard.press("Enter"); }
  };
  const outline = (target: Locator) => target.evaluate(item => getComputedStyle(item).outlineStyle);
  test(`${how}: 직접 열면 첫 단추로, 돌아와 열리면 제목으로 초점이 간다`, async ({ page }) => {
    await open(page, none);
    const home = new URL(page.url()).origin;
    await page.route("https://login.example.test/**", route => route.fulfill({ contentType: "text/html; charset=utf-8", body: `<a href="${home}/#car_error=denied">취소</a>` }));
    await press(page, entry(page));
    const close = sheet(page).getByRole("button", { name: "내 차 닫기" });
    await expect(close).toBeFocused();
    expect(await outline(close)).toBe(how === "키보드" ? "solid" : "none");
    await press(page, sheet(page).getByRole("button", { name: "현대자동차 계정으로 연결" }));
    await press(page, page.getByRole("link", { name: "취소" }));
    const title = sheet(page).getByRole("heading", { name: "내 차", exact: true });
    await expect(title).toBeFocused();
    await expect(title).toHaveCSS("outline-width", "0px");
    await page.keyboard.press("Shift+Tab");
    await expect(close).toBeFocused();
    expect(await outline(close)).toBe("solid");
    // 지도는 창보다 늦게 나올 수 있다. 돌아갈 단추가 생긴 뒤에 닫는다.
    await expect(entry(page)).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(entry(page)).toBeFocused();
  });
});

test("로그인을 거부하고 돌아오면 이유를 알린다", async ({ page }) => {
  await open(page, none, { path: "/#car_error=denied" });
  await expect(sheet(page).getByRole("status")).toHaveText("현대자동차 로그인을 마치지 않았습니다.");
  expect(page.url()).not.toContain("car_error");
});

if (fuel) {
  test("처음에는 내 차의 기름으로 시작하고, 고른 유종은 덮지 않는다", async ({ page }) => {
    await open(page, connected(gas));
    const trigger = page.locator(".public-fuel-filter-trigger");
    await expect(trigger).toContainText("경유");
    expect(await page.evaluate(() => Object.entries(localStorage).filter(([key]) => /product/i.test(key)))).toEqual([]);
    await page.goto("/?product=B027");
    await expect(trigger).toContainText("휘발유");
  });
  for (const [saved, label] of [[["B027"], "휘발유"], [[], "전체 유종"]] as const) test(`저장한 유종 ${JSON.stringify(saved)}을 내 차의 기름이 덮지 않는다`, async ({ page }) => {
    await page.addInitScript(value => localStorage.setItem("transport.public-fuel.products", value), JSON.stringify(saved));
    await open(page, connected(gas));
    await expect(entry(page)).toHaveText("내 차 312km");
    const trigger = page.locator(".public-fuel-filter-trigger");
    await expect(trigger).toContainText(label);
    await expect(trigger).not.toContainText("경유");
    expect(await page.evaluate(() => localStorage.getItem("transport.public-fuel.products"))).toBe(JSON.stringify(saved));
  });
  for (const width of [390, 1440]) test(`${width}px: 주유 경고등이 켜지면 색과 말이 바뀐다`, async ({ page }) => {
    await open(page, connected({ ...gas, range_km: 48, warnings: ["low_fuel"] }), { width });
    await expect(entry(page)).toHaveAttribute("data-warning", "true");
    await expect(entry(page)).toHaveAccessibleName(/주유 경고등이 켜졌습니다/);
    await entry(page).click();
    await expect(card(page, "초록 차")).toContainText("경고등주유");
  });
} else {
  test("PC에서 목록을 접거나 닫거나 찾는 동안에는 지도 위 단추로 연다", async ({ page }) => {
    await open(page, connected(electric, gas), { width: 1440 });
    const side = page.locator(".my-car-side:visible"), chip = page.locator(".my-car-chip:visible");
    const only = async (shown: Locator, hidden: Locator) => {
      await expect(shown).toHaveCount(1);
      await expect(hidden).toHaveCount(0);
      await shown.click();
      await expect(sheet(page)).toBeVisible();
      await page.goBack();
      await expect(sheet(page)).toHaveCount(0);
      await expect(shown).toBeFocused();
    };
    await only(side, chip);
    await page.getByRole("button", { name: "충전소 목록 접기" }).click();
    await only(chip, side);
    await expect(chip).toHaveText("내 차 42%");
    await page.getByRole("button", { name: "충전소 목록 펼치기" }).click();
    await only(side, chip);
    await page.getByRole("button", { name: "충전소 목록 닫기" }).click();
    await only(chip, side);
    await page.getByRole("button", { name: "충전소 목록", exact: true }).click();
    await only(side, chip);
    await page.getByPlaceholder("충전소명, 주소, 운영사 또는 ID").fill("가온");
    await page.keyboard.press("Enter");
    await only(chip, side);
  });
  for (const width of [390, 1440]) test(`${width}px: 충전소 상세에 내 차의 잔량과 직선거리를 보인다`, async ({ page, context }) => {
    await context.grantPermissions(["geolocation"]);
    await context.setGeolocation({ longitude: 126.978, latitude: 37.5665 });
    await open(page, connected(electric, gas), { width });
    await page.getByRole("button", { name: "내 위치로" }).click();
    await page.getByRole("region", { name: "이 화면의 충전소" }).getByRole("button", { name: /가온 공영주차장/ }).click();
    const mine = page.getByRole("dialog", { name: "가온 공영주차장" }).locator(".my-car-station");
    await expect(mine).toContainText("내 차 42%, 168km");
    await expect(mine).toContainText("여기까지 직선거리 0.1km");
    await expect(mine).toContainText("오늘 00:00 기준");
  });
}
