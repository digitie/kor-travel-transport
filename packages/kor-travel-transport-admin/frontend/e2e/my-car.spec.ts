import { expect, test, type Page } from "@playwright/test";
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
const empty = { odometer_km: null, odometer_at: null, battery_percent: null, battery_at: null, plug: null, charging: null, charge_at: null, warnings: null, range_km: null, range_at: null, fuel: null };
// 한국 시각 자정 직후에도 "오늘"이 앞날이 되지 않게 0시로 둔다.
const electric = { ...empty, id: "00000000-0000-4000-8000-000000000001", name: "하늘 차", kind: "ev", primary: !fuel, range_km: 168, range_at: kst(0, "00:00"), battery_percent: 42, battery_at: kst(0, "00:00"), plug: "none", charging: false, warnings: [] };
const gas = { ...empty, id: "00000000-0000-4000-8000-000000000002", name: "초록 차", kind: "gasoline", primary: fuel, fuel: "D047", range_km: 312, range_at: kst(1, "19:40"), odometer_km: 24180, odometer_at: kst(1, "19:40") };
type Car = { id: string; name: string; primary: boolean; fuel: string | null } & Record<string, unknown>;
type State = { state: string; notice: string | null; cars: Car[] };
const connected = (...cars: Car[]): State => ({ state: "connected", notice: null, cars });
const none: State = { state: "none", notice: null, cars: [] };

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
    if (name === "/finish") { state = connected(electric, gas); return route.fulfill({ json: state }); }
    if (method === "DELETE") { state = none; return route.fulfill({ status: 204 }); }
    if (name === "/refresh" && calls.filter(item => item === "POST /refresh").length > 1) return route.fulfill({ status: 429, headers: { "retry-after": "60" } });
    if (method === "PATCH") {
      const id = name.replace("/cars/", ""), body = route.request().postDataJSON() as { primary?: true; fuel?: string | null };
      state = { ...state, cars: state.cars.map(car => ({ ...car, ...(body.primary ? { primary: car.id === id } : {}), ...(car.id === id && "fuel" in body ? { fuel: body.fuel ?? null } : {}) })) };
    }
    return route.fulfill({ json: state });
  });
  await page.goto(path);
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
  await expect(sky).toContainText("충전충전기 연결 안 됨");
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
  for (const width of [390, 1440]) test(`${width}px: 주유 경고등이 켜지면 색과 말이 바뀐다`, async ({ page }) => {
    await open(page, connected({ ...gas, range_km: 48, warnings: ["low_fuel"] }), { width });
    await expect(entry(page)).toHaveAttribute("data-warning", "true");
    await expect(entry(page)).toHaveAccessibleName(/주유 경고등이 켜졌습니다/);
    await entry(page).click();
    await expect(card(page, "초록 차")).toContainText("경고등주유");
  });
} else {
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
