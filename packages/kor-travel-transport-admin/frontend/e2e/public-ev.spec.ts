import { expect, test, type Page, type Route } from "@playwright/test";
import { evServer } from "../playwright.shared";
import { MAP_FALLBACK_IMAGE } from "../lib/map-fallback";

if (evServer) test.use({ baseURL: evServer.origin });
test.skip(!evServer && process.env.E2E_PUBLIC_EV !== "true", "공개 충전소 지도 격리 서버 전용");

type Speed = "slow" | "fast" | "rapid" | null;
const place = (station_id: string, name: string, longitude: number, latitude: number, speed: Speed, max_kw: number | null, available: number, total: number) =>
  ({ station_id, name, address: `서울 중구 시험로 ${total}`, longitude, latitude, speed, max_kw, available, total });
const stations = [
  place("A01", "가온 공영주차장", 126.9775, 37.5672, "rapid", 200, 2, 5),
  place("B02", "나래호텔 주차장", 126.9728, 37.5702, "slow", 7, 0, 3),
  place("C03", "다온빌딩", 126.9822, 37.5698, "fast", 50, 1, 1),
  place("D04", "라온문화회관", 126.9745, 37.5641, null, null, 1, 1),
];
const chargers = [
  { id: "01", kind: "04", kw: 200, status: "2", updated: "20261221141700", speed: "rapid", kind_name: "DC콤보", status_name: "충전 대기" },
  { id: "02", kind: "04", kw: 100, status: "3", updated: "20261220090000", speed: "rapid", kind_name: "DC콤보", status_name: "충전 중" },
  { id: "03", kind: "99", kw: null, status: "77", updated: null, speed: null, kind_name: null, status_name: null },
  { id: "04", kind: "02", kw: 7, status: "9", updated: null, speed: "slow", kind_name: "AC완속", status_name: "상태 미확인" },
  { id: "05", kind: "02", kw: 7, status: "2", updated: null, speed: "slow", kind_name: "AC완속", status_name: "충전 대기" },
];
const base = { generation: "a".repeat(64), collected_at: "2026-12-08T00:15:00Z" };
const minutesAgo = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();
const counts = (items: typeof stations) => ({
  stations: items.length, chargers: items.reduce((sum, item) => sum + item.total, 0), available: items.reduce((sum, item) => sum + item.available, 0),
});

type Mock = { received?: string | null; map?: (params: URLSearchParams, route: Route) => unknown; onQuery?: (path: string, params: URLSearchParams) => void };
async function open(page: Page, { received = minutesAgo(3), map, onQuery }: Mock = {}, path = "/") {
  await page.route(url => url.hostname !== "127.0.0.1" && url.hostname !== "localhost", route => route.abort());
  await page.route("https://api.vworld.kr/req/wmts/**", route => route.fulfill({
    contentType: "image/png", headers: { "access-control-allow-origin": "*" }, body: Buffer.from(MAP_FALLBACK_IMAGE.split(",")[1], "base64"),
  }));
  await page.route("**/api/public/ev/**", async route => {
    const url = new URL(route.request().url());
    const name = url.pathname.replace("/api/public/ev/", "");
    onQuery?.(name, url.searchParams);
    const common = { ...base, status_received_at: received };
    if (name === "map") {
      const special = await map?.(url.searchParams, route);
      if (special === "handled") return;
      const speeds = url.searchParams.get("speed")?.split(",");
      const items = stations.filter(item => !speeds || (item.speed && speeds.includes(item.speed)));
      return route.fulfill({ json: { ...common, counts: counts(items), clusters: [], items, nearest: items, ...special as object } });
    }
    if (name === "search") {
      const q = url.searchParams.get("q")!;
      return route.fulfill({ json: { ...common, items: stations.filter(item => item.name.includes(q)), truncated: false } });
    }
    const station = stations.find(item => name === "stations/" + item.station_id);
    if (!station) return route.fulfill({ status: 404 });
    return route.fulfill({ json: { ...common, item: { ...station, provider_id: station.station_id, operator: "시험충전", hours: null, chargers } } });
  });
  await page.goto(path);
}
const list = (page: Page) => page.getByRole("region", { name: "이 화면의 충전소" });
const detail = (page: Page, name = "가온 공영주차장") => page.getByRole("dialog", { name });
const pin = (page: Page, name: RegExp) => page.locator(".ev-pin").and(page.getByRole("button", { name }));
const locate = (page: Page) => page.getByRole("button", { name: "내 위치로" });
const camera = (page: Page) => page.evaluate(() => {
  const map = (document.querySelector(".maplibregl-map") as unknown as { _maplibreMap: { getZoom(): number; getCenter(): { lng: number; lat: number }; isMoving(): boolean } })._maplibreMap;
  return { zoom: map.getZoom(), ...map.getCenter(), moving: map.isMoving() };
});

for (const [name, width, height] of [["휴대폰", 390, 844], ["PC", 1440, 900], ["눕힌 휴대폰", 844, 390]] as const) {
  test(`${name}: 목록, 상세, 뒤로 가기와 초점`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await open(page);
    await expect(list(page).getByRole("status")).toHaveText("충전소 4곳, 충전기 10대, 대기 4대");
    await expect(list(page)).toContainText(/대기 상태 \d+월 \d+일 (오전|오후) \d+:\d\d에 받음/);
    await expect(pin(page, /가온 공영주차장, 아주 빠른 충전, 대기 2 \/ 5대/)).toBeVisible({ timeout: 15_000 });
    const row = list(page).getByRole("button", { name: /가온 공영주차장/ });
    await row.focus();
    await page.keyboard.press("Enter");
    await expect(detail(page)).toBeFocused();
    await expect(page).toHaveURL(/\?station=A01$/);
    await expect(page).toHaveTitle("가온 공영주차장 | 전기차 충전소 지도");
    await expect(detail(page)).toContainText("아주 빠른 2대, 느린 2대, 알 수 없음 1대");
    await expect(detail(page)).toContainText("01번, 충전 대기");
    await expect(detail(page)).toContainText("02번, 충전 중");
    await expect(detail(page)).toContainText("03번, 알 수 없음");
    await expect(detail(page)).toContainText("04번, 알 수 없음");
    await expect(detail(page)).not.toContainText("코드");
    await expect(detail(page).getByRole("link", { name: /길찾기/ })).toHaveAttribute("href", /^https:\/\/map\.kakao\.com\/link\/to\//);
    await expect(page.locator('.ev-pin[aria-pressed="true"]')).toBeInViewport();
    await page.goBack();
    await expect(detail(page)).toHaveCount(0);
    await expect(row).toBeFocused();
    await expect(page).toHaveURL(/\/$/);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
  });
}

test("상태를 30분 넘게 받지 못하면 대기 수를 숨긴다", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, { received: minutesAgo(31) });
  await expect(list(page).getByRole("status")).toHaveText("충전소 4곳, 충전기 10대");
  await expect(list(page)).toContainText("대기 상태를 30분 넘게 받지 못해 대기 수를 숨겼습니다");
  await expect(list(page).getByRole("button", { name: /가온/ })).toContainText("총 5대");
  await pin(page, /가온 공영주차장, 아주 빠른 충전, 총 5대/).click({ timeout: 15_000 });
  await expect(detail(page)).toContainText("01번, 상태 확인 안 됨");
  await expect(detail(page)).not.toContainText("충전 대기");
});

test("속도 칩은 그 속도만 다시 묻고, 모두 끄면 묻지 않는다", async ({ page }) => {
  const asked: (string | null)[] = [];
  await open(page, { onQuery: (name, params) => { if (name === "map") asked.push(params.get("speed")); } });
  const chip = (name: string) => page.getByRole("group", { name: "충전 속도" }).getByRole("button", { name, exact: true });
  await expect(list(page).getByRole("status")).toContainText("4곳");
  expect(asked.at(-1)).toBeNull();
  await chip("느린").click();
  await expect(list(page).getByRole("status")).toContainText("충전소 2곳");
  expect(asked.at(-1)).toBe("fast,rapid");
  await chip("빠른").click();
  await chip("아주 빠른").click();
  await expect(list(page).getByRole("status")).toHaveText("충전 속도를 골라 주세요.");
  await expect(page.locator(".ev-pin")).toHaveCount(0);
});

test("검색은 두 글자부터 찾고, 고르면 지도를 옮기고, 뒤로 가기로 결과와 검색을 차례로 닫는다", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const asked: string[] = [];
  await open(page, { onQuery: (name, params) => { if (name === "search") asked.push(params.get("q")!); } });
  await expect(locate(page)).toBeVisible({ timeout: 15_000 });
  const input = page.getByRole("searchbox", { name: "충전소 찾기" });
  const results = page.getByRole("region", { name: "검색 결과" });
  await input.fill("나");
  await expect(results.getByRole("status")).toHaveText("두 글자부터 찾습니다.");
  await input.fill("나래");
  await expect(results.getByRole("status")).toHaveText("1곳");
  expect(asked).toEqual(["나래"]);
  await results.getByRole("button", { name: /나래호텔/ }).click();
  await expect(detail(page, "나래호텔 주차장")).toBeVisible();
  await expect.poll(async () => { const { moving, zoom, lng } = await camera(page); return !moving && zoom >= 14 && Math.abs(lng - 126.9728) < 1e-4; }).toBe(true);
  await page.goBack();
  await expect(results).toBeVisible();
  await page.goBack();
  await expect(results).toHaveCount(0);
  await expect(input).toHaveValue("");
  await input.fill("없는곳");
  await expect(results.getByRole("status")).toHaveText("'없는곳'에 맞는 곳이 없습니다.");
});

test("많으면 묶음과 가까운 곳만 보이고, 누르면 확대해 다시 묻고 결과를 읽어 준다", async ({ page }) => {
  await open(page, { map: params => Number(params.get("zoom")) < 16
    ? { counts: { stations: 420, chargers: 900, available: 300 }, items: [], clusters: [{ longitude: 126.9775, latitude: 37.5685, count: 420 }] } : undefined });
  await expect(list(page).getByRole("status")).toHaveText("충전소 420곳, 충전기 900대, 대기 300대");
  await expect(list(page)).toContainText("가까운 4곳만 보입니다");
  const cluster = page.getByRole("button", { name: /420.* 묶음, 눌러 확대/ });
  await expect(cluster).toBeVisible({ timeout: 15_000 });
  await cluster.focus();
  await page.keyboard.press("Enter");
  await expect(page.locator(".ev-pin").first()).toBeAttached();
  await expect.poll(async () => (await camera(page)).zoom).toBeCloseTo(16, 1);
  await expect(page.locator(".kt-map-shell-map > [role=status].sr-only")).not.toBeEmpty();
  await expect(cluster).toHaveCount(0);
});

test("같은 자리의 충전소는 목록에서 고르고, 뒤로 가기로 풍선만 닫는다", async ({ page }) => {
  const twins = [stations[0], { ...stations[1], longitude: stations[0].longitude, latitude: stations[0].latitude }];
  await open(page, { map: () => ({ counts: counts(twins), items: twins, nearest: twins }) });
  const group = page.getByRole("button", { name: /묶음, 눌러 고르기/ });
  await group.click({ timeout: 15_000 });
  const picker = page.getByRole("region", { name: "겹친 충전소 고르기" });
  await expect(picker.getByRole("button", { name: "가온 공영주차장" })).toBeVisible();
  await page.goBack();
  await expect(picker).toHaveCount(0);
  await group.click();
  await picker.getByRole("button", { name: "나래호텔 주차장" }).click();
  await expect(detail(page, "나래호텔 주차장")).toBeVisible();
  await expect(picker).toHaveCount(0);
});

test("공유 주소로 열고, 없는 충전소는 알린다", async ({ page }) => {
  await open(page, {}, "/?station=C03");
  await expect(detail(page, "다온빌딩")).toBeVisible();
  await expect(page.locator('.ev-pin[aria-pressed="true"]')).toBeVisible({ timeout: 15_000 });
  await expect.poll(async () => Math.abs((await camera(page)).lng - 126.9822), { timeout: 15_000 }).toBeLessThan(1e-4);
  await page.goto("/?station=Z99");
  await expect(page.getByRole("dialog", { name: "찾을 수 없습니다" }).getByRole("alert")).toContainText("없는 충전소");
});

test("미게시와 혼잡을 구분하고 다시 시도한다", async ({ page }) => {
  let state = "history";
  await open(page, { map: async (_params, route) => {
    if (state === "ok") return undefined;
    await route.fulfill(state === "history" ? { status: 503, json: { code: "EXPORT_NO_HISTORY" } } : { status: 429, headers: { "retry-after": "1" } });
    return "handled";
  } });
  const status = list(page).getByRole("status");
  await expect(status).toHaveText("아직 공개된 충전소 자료가 없습니다.");
  state = "busy";
  await page.getByRole("button", { name: "다시 시도" }).click();
  await expect(status).toContainText("몰리고");
  state = "ok";
  await page.getByRole("button", { name: "다시 시도" }).click();
  await expect(status).toContainText("충전소 4곳");
});

test("늦게 온 위치는 고른 충전소를 덮지 않고, 거부하면 까닭을 알린다", async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "geolocation", { value: {
      getCurrentPosition(success: PositionCallback, failure: PositionErrorCallback) {
        window.addEventListener("ev-position", event => {
          if ((event as CustomEvent).detail) success({ coords: { longitude: 129, latitude: 35 } } as GeolocationPosition);
          else failure({ code: 1 } as GeolocationPositionError);
        }, { once: true });
      },
    } });
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await open(page);
  const respond = (success: boolean) => page.evaluate(value => window.dispatchEvent(new CustomEvent("ev-position", { detail: value })), success);
  await locate(page).click({ timeout: 15_000 });
  await list(page).getByRole("button", { name: /가온/ }).click();
  await expect(detail(page)).toBeVisible();
  await respond(true);
  await expect(page.locator(".user-location-marker")).toHaveCount(0);
  await expect(page.locator('.ev-pin[aria-pressed="true"]')).toBeInViewport();
  await locate(page).click();
  await respond(false);
  await expect(page.getByText("브라우저의 위치 권한을 확인해 주세요", { exact: false }).first()).toBeVisible();
  await locate(page).click();
  await respond(true);
  await expect(page.locator(".user-location-marker")).toBeVisible();
  await expect.poll(async () => (await camera(page)).lng).toBeCloseTo(129, 3);
});

test("표식의 누르는 자리와 색의 명암비", async ({ page }) => {
  await open(page);
  await expect(pin(page, /가온/)).toBeVisible({ timeout: 15_000 });
  for (const mark of await page.locator(".ev-pin .kt-map-mark").all()) {
    const box = (await mark.boundingBox())!;
    expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(44);
  }
  const widths = await Promise.all([/나래/, /다온/, /가온/].map(async name => (await pin(page, name).locator(".kt-map-mark-shape").boundingBox())!.width));
  expect(widths).toEqual([30, 36, 46]);
  const ratios = await page.locator(".ev-pin .kt-map-mark-shape").evaluateAll(elements => elements.map(element => {
    const context = document.createElement("canvas").getContext("2d")!;
    const luminance = (color: string) => {
      context.fillStyle = color;
      context.fillRect(0, 0, 1, 1);
      const [r, g, b] = Array.from(context.getImageData(0, 0, 1, 1).data, v => v / 255).map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
      return r * .2126 + g * .7152 + b * .0722;
    };
    const { color, backgroundColor } = getComputedStyle(element);
    const [a, b] = [luminance(color), luminance(backgroundColor)];
    return (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
  }));
  for (const ratio of ratios) expect(ratio).toBeGreaterThanOrEqual(3);
});

test("관리자·유가 및 내부 API는 도달할 수 없다", async ({ request }) => {
  for (const path of ["/login", "/settings", "/api/auth/login", "/ev-stations", "/api/transport/transport/ev/stations",
    "/api/public/fuel/places", "/v1/service/exports/ev-stations"]) {
    expect((await request.get(path, { maxRedirects: 0 })).status()).toBe(404);
  }
  expect((await request.post("/api/public/ev/stations")).status()).toBe(405);
  expect((await request.get("/api/public/ev/stations?limit=1001")).status()).toBe(422);
});
