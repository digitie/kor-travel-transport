import { expect, test, type Locator, type Page, type Route } from "@playwright/test";
import { evServer } from "../playwright.shared";
import { MAP_FALLBACK_IMAGE } from "../lib/map-fallback";
import { trailLayers } from "./back-records";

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

type Mock = { received?: string | null; name?: string; map?: (params: URLSearchParams, route: Route) => unknown; onQuery?: (path: string, params: URLSearchParams) => void };
async function open(page: Page, { received = minutesAgo(3), name: title, map, onQuery }: Mock = {}, path = "/") {
  await page.route("**/map-auth/ev/session", route => route.fulfill({ json: { authenticated: true, remember_me: true } }));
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
    return route.fulfill({ json: { ...common, item: { ...station, name: title ?? station.name, provider_id: station.station_id, operator: "시험충전", hours: null, chargers } } });
  });
  await page.goto(path);
}
const list = (page: Page) => page.getByRole("region", { name: "이 화면의 충전소" });
const detail = (page: Page, name = "가온 공영주차장") => page.getByRole("dialog", { name });
const pin = (page: Page, name: RegExp) => page.locator(".ev-pin").and(page.getByRole("button", { name }));
const locate = (page: Page) => page.getByRole("button", { name: "내 위치로" });
/** 상세 카드가 왼쪽 406px를 가릴 때 보이는 지도의 가운데. */
const middle = (page: Page, inset = 406) => page.evaluate(left => {
  const el = document.querySelector(".maplibregl-map")! as unknown as HTMLElement & { _maplibreMap: { unproject(at: [number, number]): { lng: number; lat: number } } };
  const { lng, lat } = el._maplibreMap.unproject([(left + el.clientWidth) / 2, el.clientHeight / 2]);
  return { lng, lat };
}, inset);
const camera = (page: Page) => page.evaluate(() => {
  const map = (document.querySelector(".maplibregl-map") as unknown as { _maplibreMap: { getZoom(): number; getCenter(): { lng: number; lat: number }; isMoving(): boolean } })._maplibreMap;
  return { zoom: map.getZoom(), ...map.getCenter(), moving: map.isMoving() };
});

for (const [name, width, height] of [["휴대폰", 390, 844], ["PC", 1440, 900], ["눕힌 휴대폰", 844, 390]] as const) {
  test(`${name}: 목록, 상세, 뒤로 가기와 초점`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await open(page);
    await expect(list(page).getByRole("status")).toHaveText("충전소 4곳, 충전기 10대, 대기 4대");
    await list(page).getByLabel("대기 상태 업데이트 시각").click();
    await expect(page.getByRole("dialog")).toContainText(/대기 상태 \d+월 \d+일 (오전|오후) \d+:\d\d에 받음/);
    await page.keyboard.press("Escape");
    await expect(pin(page, /가온 공영주차장, 초급속 충전, 대기 2 \/ 5대/)).toBeVisible({ timeout: 15_000 });
    const row = list(page).getByRole("button", { name: /가온 공영주차장/ });
    await row.focus();
    await page.keyboard.press("Enter");
    await expect(detail(page)).toBeFocused();
    await expect(page).toHaveURL(/\?station=A01$/);
    await expect(page).toHaveTitle("가온 공영주차장 | 전기차 충전소 지도");
    await expect(detail(page)).toContainText("초급속 2대, 완속 2대, 알 수 없음 1대");
    await expect(detail(page)).toContainText("01번, 충전 대기");
    await expect(detail(page)).toContainText("02번, 충전 중");
    await expect(detail(page)).toContainText("03번, 알 수 없음");
    await expect(detail(page)).toContainText("04번, 알 수 없음");
    await expect(detail(page)).not.toContainText("코드");
    await expect(detail(page).getByRole("link", { name: /길찾기/ })).toHaveAttribute("href", /^https:\/\/map\.kakao\.com\/link\/to\//);
    await expect(page.locator('.ev-pin[aria-pressed="true"]')).toBeInViewport();
    expect((await detail(page).getByRole("button", { name: "닫기", exact: true }).boundingBox())!.height).toBeCloseTo(48);
    await page.goBack();
    await expect(detail(page)).toHaveCount(0);
    await expect(row).toBeFocused();
    await expect(page).toHaveURL(/\/$/);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
  });
}

/** 손가락이 `dy`만큼 미끄러지며 단추를 누른다. */
async function sloppyTap(page: Page, button: Locator, dy: number) {
  // 상세는 아래에서 올라온다. 올라오는 도중에 잰 자리를 누르면 상세 밖을 누르게 되므로, 멈추고 가려지지 않을 때까지 기다린다.
  await button.click({ trial: true });
  const box = (await button.boundingBox())!;
  const x = box.x + box.width / 2, y = box.y + box.height / 2;
  const touch = await page.context().newCDPSession(page);
  await touch.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x, y }] });
  for (const step of [.5, 1]) await touch.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x, y: y + dy * step }] });
  await touch.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
}

for (const [name, width, height] of [["PC", 1440, 900], ["태블릿", 768, 1024], ["휴대폰", 390, 844], ["눕힌 휴대폰", 844, 390], ["크게 확대한 화면", 390, 300]] as const) {
  test.describe(`${name}: 상세 닫기`, () => {
    test.use({ viewport: { width, height }, hasTouch: true });
    test("닫기 단추는 스크롤해도 남고, 손가락이 흔들려도 닫히고, 다시 열리지 않는다", async ({ page }) => {
      await open(page);
      const row = list(page).getByRole("button", { name: /가온 공영주차장/ });
      const close = detail(page).getByRole("button", { name: "닫기", exact: true });
      await expect(pin(page, /가온 공영주차장/)).toBeAttached({ timeout: 15_000 });
      const before = await still(page);
      for (const dy of [0, 9, 12, -10]) {
        await row.click();
        await expect(close).toBeInViewport({ ratio: 1 });
        await expect(close).toHaveAccessibleName("닫기");
        await page.locator('[data-slot="detail-sheet-body"]').evaluate(body => { body.scrollTop = 1e4; body.parentElement!.scrollTop = 1e4; });
        await expect(close).toBeInViewport({ ratio: 1 });
        const box = (await close.boundingBox())!;
        expect(Math.round(Math.min(box.width, box.height))).toBeGreaterThanOrEqual(44);
        await expect.poll(async () => (await camera(page)).moving).toBe(false);
        await sloppyTap(page, close, dy);
        await expect(detail(page)).toHaveCount(0);
        await expect(row).toBeFocused();
        await expect(page).toHaveURL(/\/$/);
        await expect(page.locator('.ev-pin[aria-pressed="true"]')).toHaveCount(0);
        await expectSpot(page, before);
      }
      const asked = page.waitForResponse(response => response.url().includes("/api/public/ev/map"));
      await page.evaluate(() => (document.querySelector(".maplibregl-map") as unknown as { _maplibreMap: { panBy(by: [number, number], options: object): void } })._maplibreMap.panBy([90, 0], { animate: false }));
      await asked;
      await expect(detail(page)).toHaveCount(0);
      await row.click();
      await page.keyboard.press("Escape");
      await expect(detail(page)).toHaveCount(0);
      if (width >= 800) return;
      await row.click();
      await sloppyTap(page, detail(page).getByRole("heading", { name: "가온 공영주차장" }), 220);
      await expect(detail(page)).toHaveCount(0);
      await expect(row).toBeFocused();
      await expect(page).toHaveURL(/\/$/);
    });

    test("주소로 바로 열어도 닫히고 초점은 지도로 간다", async ({ page }) => {
      await open(page, {}, "/?station=A01");
      await detail(page).getByRole("button", { name: "닫기", exact: true }).click();
      await expect(detail(page)).toHaveCount(0);
      await expect(page).toHaveURL(/\/$/);
      await expect(page.getByRole("region", { name: "충전소 지도" })).toBeFocused();
      await open(page, {}, "/?station=A01");
      await expect(detail(page)).toBeVisible();
      await page.goBack();
      await expect(detail(page)).toHaveCount(0);
      await expect(page).toHaveURL(/\/$/);
    });
  });
}

const LONG_NAME = "서울특별시 강남구 영동대로 복합환승센터 지하주차장 전기차 공용 급속충전소 제2구역";
for (const [width, height, text] of [[320, 300, 100], [320, 300, 150], [320, 300, 200], [320, 640, 100], [320, 640, 200], [320, 844, 200], [390, 844, 200]] as const) {
  test(`${width}x${height} 글자 ${text}%에서 긴 이름이 닫기와 본문을 밀어내지 않는다`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height });
    await open(page, { name: LONG_NAME }, "/?station=A01");
    const sheet = detail(page, LONG_NAME);
    await expect(sheet).toContainText("01번, 충전 대기");
    await page.evaluate(size => { document.documentElement.style.fontSize = size + "%"; }, text);
    const close = sheet.getByRole("button", { name: "닫기", exact: true });
    const heading = sheet.getByRole("heading", { name: LONG_NAME });
    const body = sheet.locator('[data-slot="detail-sheet-body"]');
    const bodyHeight = () => body.evaluate(node => Math.min(node.getBoundingClientRect().bottom, innerHeight) - node.getBoundingClientRect().top);
    await expect(close).toBeVisible();
    await expect(close).toBeInViewport({ ratio: 1 });
    const box = (await close.boundingBox())!;
    expect(Math.round(Math.min(box.width, box.height))).toBeGreaterThanOrEqual(44);
    expect(Math.round((await heading.boundingBox())!.x + (await heading.boundingBox())!.width)).toBeLessThanOrEqual(Math.round(box.x));
    // 접힌 시트에서도 이름 아래에 본문이 이어지는 것이 보여야 한다.
    await expect.poll(bodyHeight).toBeGreaterThanOrEqual(32);
    await page.screenshot({ path: testInfo.outputPath("detail.png") });
    await sheet.getByRole("button", { name: "상세 크게 보기" }).click();
    await expect(sheet).toHaveAttribute("data-expanded", "true");
    // 한 줄을 유지하고 긴 이름은 가로로 끝까지 읽는다.
    await expect(heading).toHaveCSS("white-space", "nowrap");
    await heading.focus();
    await heading.press("ArrowRight");
    await expect.poll(() => heading.evaluate(node => node.scrollWidth <= node.clientWidth || node.scrollLeft > 0)).toBe(true);
    await expect.poll(bodyHeight).toBeGreaterThanOrEqual(44);
    await expect(close).toBeInViewport({ ratio: 1 });
    await page.screenshot({ path: testInfo.outputPath("expanded.png") });
    // 아주 낮은 화면은 시트가 통째로 스크롤된다. 끝까지 내려도 위에 붙은 머리글 아래에 읽을 자리가 남는다.
    await sheet.evaluate(node => { node.scrollTop = node.scrollHeight; });
    expect(await sheet.locator('[data-slot="detail-sheet-header"]').evaluate(node => innerHeight - node.getBoundingClientRect().bottom)).toBeGreaterThanOrEqual(80);
    await expect(close).toBeInViewport({ ratio: 1 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    await close.click();
    await expect(sheet).toHaveCount(0);
  });
}

test("상세를 기다리는 동안 닫기에 둔 초점이 상세가 도착해도 남는다", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page);
  let arrive = () => {};
  const arrived = new Promise<void>(resolve => { arrive = resolve; });
  await page.route("**/api/public/ev/stations/**", async route => { await arrived; await route.fallback(); });
  await list(page).getByRole("button", { name: /가온 공영주차장/ }).click();
  await expect(detail(page).getByRole("status")).toHaveText("불러오는 중입니다.");
  const close = detail(page).getByRole("button", { name: "닫기", exact: true });
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  await expect(close).toBeFocused();
  arrive();
  await expect(detail(page)).toContainText("01번, 충전 대기");
  await expect(close).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(detail(page)).toHaveCount(0);
});

test("펼친 상세는 뒤로 가기로 접고 닫고, 닫은 뒤 새로 고쳐도 열리지 않는다", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.clock.install();
  await open(page);
  await expect(pin(page, /가온 공영주차장/)).toBeAttached({ timeout: 15_000 });
  await list(page).getByRole("button", { name: /가온 공영주차장/ }).click();
  await detail(page).getByRole("button", { name: "상세 크게 보기" }).click();
  await expect(detail(page)).toHaveAttribute("data-expanded", "true");
  await page.goBack();
  await expect(detail(page)).toHaveAttribute("data-expanded", "false");
  await expect(page).toHaveURL(/\?station=A01$/);
  await page.goBack();
  await expect(detail(page)).toHaveCount(0);
  await expect(page).toHaveURL(/\/$/);
  const again = page.waitForResponse(response => response.url().includes("/api/public/ev/map"));
  await page.clock.fastForward("05:30");
  await again;
  await expect(detail(page)).toHaveCount(0);
  await expect(page).toHaveURL(/\/$/);
});

test("상태를 30분 넘게 받지 못하면 대기 수를 숨긴다", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, { received: minutesAgo(31) });
  await expect(list(page).getByRole("status")).toHaveText("충전소 4곳, 충전기 10대");
  await list(page).getByLabel("대기 상태 업데이트 시각").click();
  await expect(page.getByRole("dialog")).toContainText("대기 상태를 30분 넘게 받지 못해 대기 수를 숨겼습니다");
  await page.keyboard.press("Escape");
  await expect(list(page).getByRole("button", { name: /가온/ })).toContainText("총 5대");
  await pin(page, /가온 공영주차장, 초급속 충전, 총 5대/).click({ timeout: 15_000 });
  await expect(detail(page)).toContainText("01번, 상태 확인 안 됨");
  await expect(detail(page)).not.toContainText("충전 대기");
});

test("속도 칩은 그 속도만 다시 묻고, 모두 끄면 묻지 않는다", async ({ page }) => {
  const asked: (string | null)[] = [];
  await open(page, { onQuery: (name, params) => { if (name === "map") asked.push(params.get("speed")); } });
  const chip = (name: string) => page.getByRole("group", { name: "충전 속도" }).getByRole("button", { name, exact: true });
  await expect(list(page).getByRole("status")).toContainText("4곳");
  expect(asked.at(-1)).toBeNull();
  await chip("완속").click();
  await expect(list(page).getByRole("status")).toContainText("충전소 2곳");
  expect(asked.at(-1)).toBe("fast,rapid");
  await chip("급속").click();
  await chip("초급속").click();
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
  await list(page).getByLabel("대기 상태 업데이트 시각").click();
  await expect(page.getByRole("dialog")).toContainText("가까운 4곳만 보입니다");
  await page.keyboard.press("Escape");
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
  await expect.poll(async () => Math.abs((await middle(page)).lng - 126.9822), { timeout: 15_000 }).toBeLessThan(1e-4);
  await page.goto("/?station=Z99");
  await expect(page.getByRole("dialog", { name: "찾을 수 없습니다" }).getByRole("alert")).toContainText("없는 충전소");
});

test("미게시와 혼잡을 구분하고 다시 시도한다", async ({ page }) => {
  let state = "history";
  await open(page, { map: async (_params, route) => {
    if (state === "ok") return undefined;
    await route.fulfill(state === "history" ? { status: 503, json: { code: "EXPORT_NO_HISTORY" } } : { status: 429, headers: { "retry-after": "10" } });
    return "handled";
  } });
  const status = list(page).getByRole("status");
  await expect(status).toHaveText("아직 공개된 충전소 자료가 없습니다.");
  // 되묻는 때가 5초보다 멀면 기다리지 않고 바로 알린다.
  state = "busy";
  await page.getByRole("button", { name: "다시 시도" }).click();
  await expect(status).toContainText("몰리고");
  state = "ok";
  await page.getByRole("button", { name: "다시 시도" }).click();
  await expect(status).toContainText("충전소 4곳");
});

test("혼잡하면 보이던 표식과 목록을 두고 Retry-After 뒤 한 번만 다시 묻는다", async ({ page }) => {
  let busy = false;
  const asked: { path: string; at: number }[] = [];
  await open(page, { onQuery: (name, params) => { if (name === "map") asked.push({ path: params.toString(), at: Date.now() }); }, map: async (_params, route) => {
    if (!busy) return undefined;
    await route.fulfill({ status: 429, headers: { "retry-after": "2" } });
    return "handled";
  } });
  const status = list(page).getByRole("status");
  const chip = (name: string) => page.getByRole("button", { name, exact: true });
  const again = page.getByRole("button", { name: "다시 시도" });
  const kept = async () => {
    await expect(pin(page, /가온 공영주차장/)).toBeVisible();
    await expect(list(page).getByRole("button", { name: /가온 공영주차장/ })).toBeVisible();
    await expect(again).toHaveCount(0);
  };
  await expect(status).toContainText("충전소 4곳");
  await expect(pin(page, /가온 공영주차장/)).toBeVisible({ timeout: 15_000 });

  // 다시 물어 답이 오면 이어서 보인다.
  busy = true;
  let from = asked.length;
  await chip("완속").click();
  await expect.poll(() => asked.length).toBe(from + 1);
  await page.waitForTimeout(600);
  await kept();
  busy = false;
  await expect(status).toContainText("충전소 2곳", { timeout: 6_000 });
  expect(asked).toHaveLength(from + 2);
  expect(asked[from + 1].path).toBe(asked[from].path);
  expect(asked[from + 1].at - asked[from].at).toBeGreaterThanOrEqual(1_900);

  // 기다리는 동안 조건이 바뀌면 예약한 요청은 보내지 않는다.
  busy = true;
  from = asked.length;
  await chip("급속").click();
  await expect.poll(() => asked.length).toBe(from + 1);
  await kept();
  busy = false;
  await chip("완속").click();
  await expect(status).toContainText("충전소 2곳");
  await page.waitForTimeout(3_500);
  expect(asked).toHaveLength(from + 2);
  expect(asked[from + 1].path).not.toBe(asked[from].path);

  // 또 실패하면 그만두고 단추를 보인다.
  busy = true;
  from = asked.length;
  await chip("급속").click();
  await expect(again).toBeVisible({ timeout: 6_000 });
  await page.waitForTimeout(3_500);
  expect(asked).toHaveLength(from + 2);
});

test("다시 시도를 키보드로 눌러도 초점이 그 자리에 남는다", async ({ page }) => {
  let failing = true;
  const fail = async (route: Route) => { if (failing) await route.fulfill({ status: 500 }); else await route.fallback(); };
  await open(page);
  await page.route("**/api/public/ev/search?**", fail);
  await page.route("**/api/public/ev/stations/**", fail);
  await page.route("**/api/public/ev/map?**", fail);
  await page.reload();
  const again = page.getByRole("button", { name: "다시 시도" });
  const press = async () => { await again.focus(); await page.keyboard.press("Enter"); };
  const inside = (selector: string) => page.evaluate(value => !!document.activeElement?.closest(value), selector);

  // 목록: 또 실패해도, 성공해도 초점은 시트에 있고 Tab은 그다음 줄로 간다.
  await expect(again).toBeVisible();
  await press();
  await expect(again).toBeVisible();
  const retryBox = list(page).locator(".ev-retry-box");
  await expect(retryBox).toBeFocused();
  await expect(retryBox).toHaveCSS("outline-style", "solid");
  await page.keyboard.press("Tab");
  await expect(again).toBeFocused();
  failing = false;
  await press();
  await expect(list(page).getByRole("status")).toContainText("충전소 4곳");
  await expect(retryBox).toBeFocused();
  await expect(again).toHaveCount(0);
  await page.keyboard.press("Tab");
  expect(await inside(".kt-map-shell-list .kt-map-shell-scroll")).toBe(true);

  // 상세: 창으로 초점이 간다. 목록이 옆에 남아 있어 상세의 단추를 따로 찾는다.
  const retryDetail = detail(page).getByRole("button", { name: "다시 시도" });
  const pressDetail = async () => { await retryDetail.focus(); await page.keyboard.press("Enter"); };
  failing = true;
  await list(page).getByRole("button", { name: /가온 공영주차장/ }).click();
  await pressDetail();
  await expect(retryDetail).toBeVisible();
  await expect(detail(page)).toBeFocused();
  failing = false;
  await pressDetail();
  await expect(detail(page)).toContainText("시험충전");
  await expect(detail(page)).toBeFocused();
  await page.goBack();
  await expect(detail(page)).toHaveCount(0);

  // 검색 결과
  const found = page.getByRole("region", { name: "검색 결과" });
  const retry = found.getByRole("button", { name: "다시 시도" });
  failing = true;
  await page.getByRole("searchbox").fill("가온");
  await retry.focus();
  await page.keyboard.press("Enter");
  await expect(retry).toBeVisible();
  const searchRetry = found.locator(".ev-retry-box");
  await expect(searchRetry).toBeFocused();
  await expect(searchRetry).toHaveCSS("outline-style", "solid");
  expect(await searchRetry.evaluate(node => parseFloat(getComputedStyle(node).outlineWidth))).toBeGreaterThan(0);
  failing = false;
  await retry.focus();
  await page.keyboard.press("Enter");
  await expect(found.getByRole("button", { name: /가온/ })).toBeVisible();
  await expect(searchRetry).toBeFocused();
  await expect(retry).toHaveCount(0);
});

/** 안내의 모서리와 단추를 실제로 누를 수 있는지. 안내의 안쪽 스크롤 밖에 있는 단추는 먼저 보이게 옮긴다. */
const coveredBy = (page: Page) => page.locator('[data-slot="basemap-notice"]').evaluate(notice => {
  const at = (element: Element, points: number[][]) => {
    const box = element.getBoundingClientRect();
    return points.flatMap(([x, y]) => {
      const top = document.elementFromPoint(box.x + box.width * x, box.y + box.height * y);
      return notice.contains(top) ? [] : [`${element.tagName}: ${top?.outerHTML.slice(0, 80)}`];
    });
  };
  const corners = [[.5, .5], [.04, .15], [.96, .15], [.04, .85], [.96, .85]];
  const covered = at(notice, corners);
  for (const button of notice.querySelectorAll("button")) {
    button.scrollIntoView({ block: "nearest" });
    covered.push(...at(button, corners));
  }
  notice.scrollTop = 0;
  return covered;
});
const overlaps = (page: Page, selector: string) => page.evaluate(value => {
  const a = document.querySelector('[data-slot="basemap-notice"]')!.getBoundingClientRect();
  return [...document.querySelectorAll(value)].filter(element => element.checkVisibility()).filter(element => {
    const b = element.getBoundingClientRect();
    return a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
  }).map(element => element.className);
}, selector);

for (const [width, height] of [[390, 844], [390, 667], [320, 568], [320, 640], [360, 640], [390, 480], [768, 1024], [844, 390], [1440, 900]] as const) {
  test(`${width}x${height} 바탕지도가 끊기면 목록과 상세에서 안내와 다시 불러오기가 보이고 눌린다`, async ({ page }, testInfo) => {
    const wide = width >= 1024 || (width >= 600 && height <= 480);
    await page.setViewportSize({ width, height });
    let tiles = 0;
    await open(page);
    await page.route("https://api.vworld.kr/**", route => { tiles += 1; return route.fulfill({ status: 503, body: "" }); });
    await page.reload();
    const notice = page.locator('[data-slot="basemap-notice"]');
    const reload = notice.getByRole("button", { name: "바탕지도 다시 불러오기" });
    const shot = async (name: string) => { await page.screenshot({ path: testInfo.outputPath(`ev-basemap-${name}-${width}x${height}.png`) }); };
    const clear = async (name: string) => {
      await expect(notice).toBeVisible({ timeout: 30_000 });
      await expect.poll(() => coveredBy(page), { message: `${name}: 안내를 덮은 것` }).toEqual([]);
      expect(await overlaps(page, ".maplibregl-ctrl-attrib, .kt-map-shell-locate, .kt-map-shell-search"), `${name}: 안내가 덮은 것`).toEqual([]);
      await shot(name);
    };
    await expect(list(page).getByRole("status")).toContainText("충전소 4곳");
    await clear("list");
    // 안내가 줄어 안에서 스크롤하지 않고 단추까지 한 번에 보인다. 아주 낮은 화면(390x480)만 스크롤한다.
    if (height >= 560 || wide) expect(await notice.evaluate(node => node.scrollHeight - node.clientHeight)).toBeLessThanOrEqual(1);
    const before = tiles;
    await reload.click();
    await expect.poll(() => tiles).toBeGreaterThan(before);
    await clear("list");

    if (!wide) {
      // 크게 펼친 목록은 지도와 안내를 함께 덮는다. 가린 단추에는 초점이 가지 않고, 줄이면 다시 보인다.
      await page.getByRole("button", { name: "목록 크게 보기" }).click();
      await expect(notice).toBeHidden();
      await page.waitForTimeout(400);
      await shot("list-expanded");
      await page.getByRole("button", { name: "목록 줄이기" }).click();
      await clear("list");
    }
    await list(page).getByRole("button", { name: /가온 공영주차장/ }).click();
    await expect(detail(page)).toContainText("시험충전");
    await clear("detail");
    await reload.click();
    if (!wide) {
      await detail(page).getByRole("button", { name: "상세 크게 보기" }).click();
      await expect(notice).toBeHidden();
      await page.waitForTimeout(400);
      await shot("detail-expanded");
      await page.goBack();
      await clear("detail");
    }
    await notice.getByRole("button", { name: "바탕지도 안내 닫기" }).click();
    await expect(notice).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
  });
}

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
  await expect.poll(async () => (await middle(page)).lng).toBeCloseTo(129, 3);
});

test("표식의 누르는 자리와 색의 명암비", async ({ page }) => {
  await open(page);
  await expect(pin(page, /가온/)).toBeVisible({ timeout: 15_000 });
  for (const mark of await page.locator(".ev-pin .kt-map-mark").all()) {
    const box = (await mark.boundingBox())!;
    expect(Math.round(Math.min(box.width, box.height))).toBeGreaterThanOrEqual(44);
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

test("목록을 요약만 남기거나 닫고 다시 연다", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 });
  await open(page);
  const panel = list(page);
  await expect(panel.getByRole("status")).toContainText("충전소 4곳");
  await panel.getByLabel("충전소 목록 접기").click();
  await expect(panel.getByRole("status")).toBeVisible();
  await expect(panel.getByRole("button", { name: /가온/ })).toHaveCount(0);
  await panel.getByLabel("충전소 목록 펼치기").click();
  await panel.getByLabel("충전소 목록 닫기").click();
  await expect(panel).toBeHidden();
  await page.getByRole("button", { name: "충전소 목록", exact: true }).click();
  await expect(panel.getByRole("button", { name: /가온/ })).toBeVisible();
});

test("충전소 상세에서 업데이트 시각을 열고 상세로 돌아온다", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, {}, "/?station=A01");
  const info = detail(page).getByLabel("대기 상태 업데이트 시각");
  await info.click();
  await expect(page.getByText(/대기 상태 .*에 받음/)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(info).toBeFocused();
});

test.describe("휴대폰에서 충전소 상세를 연달아 조작", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, reducedMotion: "no-preference" });

  test("첫 상세를 밀어 닫는 도중 다른 표식을 선택하면 새 상세와 주소가 남는다", async ({ page }) => {
    await page.clock.install();
    await open(page);
    await expect(pin(page, /나래호텔 주차장/)).toBeAttached({ timeout: 15_000 });
    await list(page).getByRole("button", { name: /가온 공영주차장/ }).click();
    await expect(detail(page)).toContainText("시험충전");
    await expect(page).toHaveURL(/\?station=A01$/);
    const next = pin(page, /나래호텔 주차장/);
    await expect(next).toBeAttached();
    // 같은 브라우저 작업 안에서 두 번째 표식을 눌러 닫기 타이머보다 앞서 선택한다.
    const closing = await detail(page).evaluate(sheet => {
      const marker = document.querySelector<HTMLElement>('.ev-pin[aria-label*="나래호텔 주차장"]');
      if (!marker) throw new Error("두 번째 충전소 표식 없음");
      const touch = (type: string, y: number) => {
        const point = new Touch({ identifier: 1, target: sheet, clientX: 150, clientY: y });
        sheet.dispatchEvent(new TouchEvent(type, {
          bubbles: true, cancelable: true, touches: type === "touchend" ? [] : [point], changedTouches: [point],
        }));
      };
      touch("touchstart", 410);
      touch("touchmove", 570);
      touch("touchend", 570);
      const transform = sheet.style.transform;
      marker.click();
      return transform;
    });
    expect(closing).toBe("translateY(100%)");
    await page.clock.runFor(400);
    const second = detail(page, "나래호텔 주차장");
    await expect(second).toBeVisible();
    await expect(second).toContainText("시험충전");
    await expect(second).toHaveAttribute("data-expanded", "false");
    expect(await second.evaluate(sheet => sheet.style.transform)).toBe("");
    await expect(page).toHaveURL(/\?station=B02$/);
    await expect(next).toHaveAttribute("aria-pressed", "true");
    await page.goBack();
    await expect(second).toHaveCount(0);
    await expect(page).toHaveURL(/\/$/);
  });
});

const rowNames = (page: Page) => list(page).locator(".kt-map-row [data-station]").evaluateAll(marks => marks.map(mark => (mark as HTMLElement).dataset.station));

test("목록 옆에 상세를 두면 순서가 그대로이고, 거듭 눌러도 상세는 하나이며, 지도를 움직이면 순서를 새로 고친다", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await open(page);
  await expect(list(page).getByRole("status")).toContainText("충전소 4곳");
  await expect(pin(page, /가온/)).toBeVisible({ timeout: 15_000 });
  const names = await rowNames(page);
  expect(names[0]).not.toBe("D04");
  const row = list(page).getByRole("button", { name: /라온문화회관/ });
  for (let i = 0; i < 3; i++) await row.click();
  const shown = detail(page, "라온문화회관");
  await expect(shown).toHaveCount(1);
  await expect.poll(async () => Math.abs((await middle(page)).lat - 37.5641)).toBeLessThan(1e-4);
  await page.waitForTimeout(800);
  expect(await rowNames(page)).toEqual(names);

  const card = (await shown.boundingBox())!, side = (await list(page).boundingBox())!;
  expect(side.width).toBeGreaterThanOrEqual(399);
  expect(side.width).toBeLessThanOrEqual(400);
  expect([Math.round(card.x), Math.round(card.y), Math.round(card.width)]).toEqual([416, 16, 390]);
  // 카드를 뺀 부분의 가운데를 기준으로 확대해 고른 곳이 화면에 남는다.
  const zoom = (await camera(page)).zoom;
  for (let i = 1; i <= 3; i++) {
    await page.getByRole("button", { name: "확대", exact: true }).click();
    await expect.poll(() => camera(page)).toMatchObject({ moving: false, zoom: expect.closeTo(zoom + i, 4) });
  }
  const chosen = (await page.locator('.ev-pin[aria-pressed="true"]').boundingBox())!;
  expect(chosen.x).toBeGreaterThan(card.x + card.width);
  expect(chosen.x + chosen.width).toBeLessThan(1440);
  await expect.poll(async () => (await rowNames(page))[0]).toBe("D04");

  await page.goBack();
  await expect(shown).toHaveCount(0);
  await expect(list(page)).toBeVisible();
});

test("상세 카드에 가린 표식에 초점이 가거나 겹친 곳을 고르는 창이 가리면 카드 밖으로 나온다", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const twins = [place("T01", "겹침 하나", 126.9728, 37.5702, "slow", 7, 0, 3), place("T02", "겹침 둘", 126.9728, 37.5702, "fast", 50, 1, 1)];
  const items = [stations[0], stations[3], ...twins];
  await open(page, { map: () => ({ counts: counts(items), items, nearest: items }) });
  await list(page).getByRole("button", { name: /가온 공영주차장/ }).click();
  await expect(detail(page)).toBeVisible();
  await expect.poll(async () => Math.abs((await middle(page)).lng - 126.9775)).toBeLessThan(1e-4);
  const card = (await detail(page).boundingBox())!;
  const put = (at: [number, number], x: number) => page.evaluate(({ at, x }) => {
    const map = (document.querySelector(".maplibregl-map") as unknown as { _maplibreMap: { project(at: [number, number]): { x: number; y: number }; panBy(by: [number, number], options: object): void } })._maplibreMap;
    const point = map.project(at);
    map.panBy([point.x - x, point.y - 200], { animate: false });
  }, { at, x });

  await put([126.9745, 37.5641], 200);
  const covered = pin(page, /라온문화회관/);
  await page.keyboard.press("Shift");
  await covered.focus();
  await expect.poll(async () => (await covered.boundingBox())!.x).toBeGreaterThanOrEqual(card.x + card.width);

  await put([126.9728, 37.5702], 440);
  await page.getByRole("button", { name: /2곳 묶음/ }).click();
  const picker = page.getByRole("region", { name: "겹친 충전소 고르기" });
  await expect.poll(async () => (await picker.boundingBox())!.x).toBeGreaterThanOrEqual(card.x + card.width);
  await picker.getByRole("button", { name: "겹침 하나" }).click();
  await expect(detail(page)).toHaveCount(0);
  await expect(picker).toHaveCount(0);
});

test("눕힌 휴대폰(667x375)은 왼쪽 칸이 화면의 절반을 넘지 않고 확대 단추가 없다", async ({ page }) => {
  await page.setViewportSize({ width: 667, height: 375 });
  await open(page);
  expect((await list(page).boundingBox())!.width).toBeLessThanOrEqual(334);
  await expect(locate(page)).toBeVisible();
  await expect(page.getByRole("button", { name: "확대", exact: true })).toBeHidden();
});

for (const width of [700, 1023]) {
  test(`${width}px 검색 결과는 목록과 같은 640px로 가운데에 있다`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await open(page);
    const sheet = (await list(page).boundingBox())!;
    expect(Math.round(sheet.width)).toBe(640);
    expect(Math.abs(sheet.x - (width - 640) / 2)).toBeLessThanOrEqual(1);
    await page.getByRole("searchbox").fill("가온");
    const row = page.getByRole("region", { name: "검색 결과" }).getByRole("button", { name: /가온/ });
    await expect(row).toBeVisible();
    const box = (await row.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(sheet.x); expect(box.x + box.width).toBeLessThanOrEqual(sheet.x + 641);
    const [search, logout, clear] = await Promise.all([page.getByRole("searchbox"), page.getByRole("button", { name: "로그아웃" }), page.locator(".kt-map-shell-search button")].map(async item => (await item.boundingBox())!));
    expect(logout.x - search.x - search.width).toBeCloseTo(8, 0);
    expect(Math.min(clear.width, clear.height)).toBeGreaterThanOrEqual(48);
  });
}

for (const width of [320, 390, 768]) {
  test(`${width}px 시트의 손잡이는 48px 높이로 눌리고 아래 줄의 단추를 가리지 않는다`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await open(page);
    /** 손잡이 가운데에서 아래로 내려가며 손잡이가 눌리는 높이를 잰다. */
    const reach = (selector: string) => page.locator(selector).evaluate(handle => {
      const box = handle.getBoundingClientRect(), left = box.left + box.width / 2 - 10;
      let height = 0;
      while (height < 80 && handle.contains(document.elementFromPoint(left, box.top + height + 0.5))) height += 1;
      return height;
    });
    const clear = (area: Locator) => area.locator("button:visible").evaluateAll(buttons => buttons.every(button => {
      const box = button.getBoundingClientRect();
      return button.contains(document.elementFromPoint(box.left + box.width / 2, box.top + 4));
    }));
    await expect(list(page)).toBeVisible();
    expect(await reach(".kt-map-shell-list .kt-map-shell-handle")).toBeGreaterThanOrEqual(47);
    expect(await clear(list(page).locator(".kt-map-shell-head"))).toBe(true);
    await list(page).getByRole("button", { name: /가온 공영주차장/ }).click();
    await expect(detail(page)).toBeVisible();
    await page.waitForTimeout(400);
    expect(await reach(".kt-map-shell-detail .kt-detail-sheet-handle")).toBeGreaterThanOrEqual(47);
    expect(await clear(detail(page).locator(".kt-detail-sheet-header"))).toBe(true);
  });
}

for (const width of [1024, 1440]) {
  test(`${width}px 검색칸의 양옆 여백이 같고 칩, 상세와 겹치지 않는다`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await open(page);
    const side = (await list(page).boundingBox())!, search = (await page.getByRole("searchbox").boundingBox())!;
    expect(Math.abs(search.x - side.x - (side.x + side.width - search.x - search.width))).toBeLessThanOrEqual(1);
    const chip = (await page.locator(".kt-map-shell-chip").first().boundingBox())!;
    expect(chip.y - search.y - search.height).toBeGreaterThanOrEqual(8);
    if (width >= 1200) return;
    await list(page).getByRole("button", { name: /가온 공영주차장/ }).click();
    await expect(detail(page)).toBeVisible();
    await expect.poll(async () => (await detail(page).boundingBox())!.y - search.y - search.height).toBeGreaterThanOrEqual(8);
  });
}

test("568x320 바탕지도 안내가 찌그러지지 않고 다시 불러오기가 눌린다", async ({ page }) => {
  await page.setViewportSize({ width: 568, height: 320 });
  await open(page);
  await page.route("https://api.vworld.kr/**", route => route.fulfill({ status: 503, body: "" }));
  await page.reload();
  const notice = page.locator('[data-slot="basemap-notice"]');
  await expect(notice).toBeVisible({ timeout: 30_000 });
  expect(await notice.evaluate(node => node.scrollHeight - node.clientHeight)).toBeLessThanOrEqual(1);
  await expect.poll(() => coveredBy(page)).toEqual([]);
});

for (const [width, height, text] of [[320, 640, 100], [390, 844, 100], [390, 844, 200], [1440, 900, 100], [320, 256, 100]] as const) {
  test(`${width}x${height} 글자 ${text}% 목록 머리의 개수, 빈 상태, 오류 문구가 잘리지 않는다`, async ({ page }) => {
    let answer: "ok" | "empty" | "failed" = "ok";
    await page.setViewportSize({ width, height });
    await open(page, { map: async (_, route) => {
      if (answer === "failed") { await route.fulfill({ status: 503, json: {} }); return "handled"; }
      return answer === "empty" ? { counts: { stations: 0, chargers: 0, available: 0 }, items: [], nearest: [] } : {};
    } });
    if (text === 200) await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
    const status = list(page).getByRole("status");
    const whole = () => status.evaluate(node => {
      const range = document.createRange(); range.selectNodeContents(node);
      const box = node.getBoundingClientRect(), close = node.parentElement!.lastElementChild!.getBoundingClientRect();
      const rects = [...range.getClientRects()].filter(rect => rect.width > 1);
      return { cut: node.scrollWidth - node.clientWidth > 1 || rects.some(rect => rect.right > box.right + 1), button: Math.round(close.width), out: close.right > innerWidth };
    });
    for (const [next, words] of [["ok", "대기"], ["empty", "이 화면에는 없습니다"], ["failed", "조회가 몰리고 있습니다. 잠시 후 다시 시도해 주세요."]] as const) {
      answer = next;
      if (next !== "ok") await page.reload();
      if (text === 200) await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
      await expect(status).toContainText(words, { timeout: 15_000 });
      expect(await whole(), words).toEqual({ cut: false, button: 48, out: false });
    }
  });
}

for (const [width, height] of [[390, 844], [667, 375], [1440, 900]] as const) {
  test(`${width}x${height} 속도 칩의 누르는 높이는 48px이다`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await open(page);
    const chips = page.locator(".kt-map-shell-chip");
    await expect(chips.first()).toBeVisible();
    for (const chip of await chips.all()) {
      await chip.scrollIntoViewIfNeeded();
      expect(await chip.evaluate(node => {
        const box = node.getBoundingClientRect(), x = box.x + box.width / 2;
        const hit = (y: number) => node.contains(document.elementFromPoint(x, y));
        let top = box.y + 1, bottom = box.bottom - 1;
        while (hit(top - 1)) top--;
        while (hit(bottom + 1)) bottom++;
        return Math.round(bottom - top + 1);
      })).toBeGreaterThanOrEqual(47);
    }
  });
}

test.describe("터치 화면", () => {
  test.use({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } });
  test("글자 200%에서도 로그아웃, 내 위치, 상세 닫기는 48px이다", async ({ page }) => {
    await open(page);
    await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
    const size = async (control: Locator) => { const box = (await control.boundingBox())!; return [Math.round(box.width), Math.round(box.height)]; };
    expect(await size(page.getByRole("button", { name: "로그아웃" }))).toEqual([48, 48]);
    expect(await size(locate(page))).toEqual([48, 48]);
    await list(page).getByRole("button", { name: /가온 공영주차장/ }).click();
    expect(await size(detail(page).getByRole("button", { name: "닫기", exact: true }))).toEqual([48, 48]);
  });
});

for (const [width, height] of [[320, 640], [390, 844], [768, 1024], [1440, 900]]) for (const cause of ["503", "연결 끊김"]) {
  test(`${width}px 지도 조회가 실패해도(${cause}) 스스로 되풀이해 조회하지 않는다`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    let failing = false, asked = 0;
    await open(page, { map: async (_, route) => {
      asked += 1;
      if (!failing) return {};
      await (cause === "503" ? route.fulfill({ status: 503, json: {} }) : route.abort());
      return "handled";
    } });
    await expect(list(page).getByText("가온 공영주차장")).toBeVisible();
    await page.waitForTimeout(1_000);
    failing = true;
    // 지도를 손으로 옮겨 새 범위를 조회하게 한다.
    const map = (await page.locator(".maplibregl-map").boundingBox())!;
    const before = asked, x = map.x + map.width - 60, y = map.y + 160;
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x - 120, y + 40, { steps: 6 });
    await page.mouse.up();
    await expect.poll(() => asked).toBeGreaterThan(before);
    await expect(page.getByRole("button", { name: "다시 시도" }).first()).toBeVisible({ timeout: 15_000 });
    await page.waitForTimeout(2_000);
    const failed = asked;
    await page.waitForTimeout(10_000);
    expect(asked).toBe(failed);
  });
}

const chip = (page: Page) => page.getByRole("button", { name: "이전 위치로" });
const still = async (page: Page) => { await expect.poll(async () => (await camera(page)).moving).toBe(false); return camera(page); };
/** 지도가 `spot`의 중심과 확대로 돌아왔다. */
const expectSpot = (page: Page, spot: { lng: number; lat: number; zoom: number }) => expect.poll(() => camera(page))
  .toMatchObject({ moving: false, lng: expect.closeTo(spot.lng, 5), lat: expect.closeTo(spot.lat, 5), zoom: expect.closeTo(spot.zoom, 3) });
/** 지도를 손으로 끈다. 상세 카드나 시트가 가리지 않은 위쪽에서 시작한다. */
async function panByHand(page: Page) {
  const box = (await page.locator(".maplibregl-map").boundingBox())!, before = await camera(page);
  const x = box.x + box.width - 90, y = box.y + 200;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x - 60, y + 40, { steps: 5 });
  await page.mouse.up();
  expect((await still(page)).lng).not.toBeCloseTo(before.lng, 4);
}
async function openMap(page: Page, width: number, mock: Mock = {}) {
  await page.setViewportSize({ width, height: width < 1000 ? 844 : 900 });
  await open(page, mock);
  await expect(pin(page, /가온 공영주차장/)).toBeAttached({ timeout: 15_000 });
  return still(page);
}
const searchResults = (page: Page) => page.getByRole("region", { name: "검색 결과" });

test.describe("뒤로 가기: 앱이 옮긴 지도", () => {
  test.use({ reducedMotion: "reduce" });

  for (const width of [390, 1440]) {
    for (const from of ["목록", "표식"] as const) test(`${width}px ${from}에서 연 상세는 어떻게 닫아도 지도가 누르기 전으로 함께 돌아간다`, async ({ page }) => {
      const before = await openMap(page, width);
      const name = "다온빌딩", names = await rowNames(page);
      for (const by of ["뒤로", "X", "Escape"]) for (const hand of [false, true]) {
        await (from === "목록" ? list(page).getByRole("button", { name: /다온빌딩/ }) : pin(page, /다온빌딩/)).click();
        await expect(detail(page, name)).toBeVisible();
        expect((await still(page)).lng).not.toBeCloseTo(before.lng, 4);
        await expect(chip(page)).toHaveCount(0);
        if (hand) await panByHand(page);
        if (by === "뒤로") await page.goBack();
        if (by === "X") await detail(page, name).getByRole("button", { name: "닫기", exact: true }).click();
        if (by === "Escape") { await detail(page, name).focus(); await page.keyboard.press("Escape"); }
        await expect(detail(page, name)).toHaveCount(0);
        await expectSpot(page, before);
        await expect(chip(page)).toHaveCount(0);
        await expect.poll(() => rowNames(page)).toEqual(names);
        // 지도를 손으로 만졌으면 초점은 쓰던 지도에 남는다.
        if (from === "목록" && !hand) await expect(list(page).getByRole("button", { name: /다온빌딩/ })).toBeFocused();
        await expect.poll(() => trailLayers(page)).toBe(0);
      }
    });

    test(`${width}px 상세를 연 채 묶음으로 옮긴 지도는 따로 한 단계로 돌아가고, 닫으면 누르기 전으로 간다`, async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      // 상세를 열면 지도 위쪽에 남는 묶음 하나를 함께 보인다.
      await open(page, { map: () => ({ clusters: [{ longitude: 126.9835, latitude: 37.5715, count: 420 }] }) });
      await expect(pin(page, /다온빌딩/)).toBeAttached({ timeout: 15_000 });
      const before = await still(page), group = page.getByRole("button", { name: /420.* 묶음, 눌러 확대/ });
      for (const by of ["뒤로", "X"]) {
        await list(page).getByRole("button", { name: /다온빌딩/ }).click();
        const opened = await still(page);
        await group.click();
        await expect.poll(async () => (await camera(page)).zoom).toBeCloseTo(opened.zoom + 2, 1);
        if (by === "뒤로") {
          await page.goBack();
          await expectSpot(page, opened);
          await expect(detail(page, "다온빌딩")).toBeVisible();
          await page.goBack();
        } else await detail(page, "다온빌딩").getByRole("button", { name: "닫기", exact: true }).click();
        await expect(detail(page, "다온빌딩")).toHaveCount(0);
        await expectSpot(page, before);
        await expect(chip(page)).toHaveCount(0);
        await expect.poll(() => trailLayers(page)).toBe(0);
      }
    });

    test(`${width}px 묶음 확대는 뒤로 가기로 하나씩 돌아간다`, async ({ page }, testInfo) => {
      await page.setViewportSize({ width, height: 844 });
      await open(page, { map: params => ({ counts: { stations: 420, chargers: 900, available: 300 }, items: [],
        clusters: [{ longitude: 126.98, latitude: 37.57, count: Number(params.get("zoom")) < 15 ? 420 : 77 }] }) });
      const group = (count: number) => page.getByRole("button", { name: new RegExp(`${count}.* 묶음, 눌러 확대`) });
      await expect(group(420)).toBeVisible({ timeout: 15_000 });
      const first = await still(page);
      await group(420).click();
      await expect(group(77)).toBeVisible();
      const second = await still(page);
      await page.screenshot({ path: testInfo.outputPath("chip.png") });
      expect(second.zoom).toBeCloseTo(first.zoom + 2, 1);
      await group(77).click();
      await expect.poll(async () => (await camera(page)).zoom).toBeCloseTo(second.zoom + 2, 1);
      await page.goBack();
      await expectSpot(page, second);
      await expect(chip(page)).toBeVisible();
      await page.goBack();
      await expectSpot(page, first);
      await expect(chip(page)).toHaveCount(0);
    });

    test(`${width}px 내 위치로 옮긴 지도는 뒤로 가기로 직전 자리와 목록 기준까지 돌아간다`, async ({ page, context }) => {
      await context.grantPermissions(["geolocation"]);
      await context.setGeolocation({ longitude: 127.1, latitude: 37.5 });
      const before = await openMap(page, width);
      await expect(list(page).getByText("지도 가운데에서 가까운 순서입니다.")).toBeAttached();
      await locate(page).click();
      await expect(chip(page)).toBeVisible();
      expect((await still(page)).lng).toBeCloseTo(127.1, 1);
      await expect(list(page).getByText("내 위치에서 가까운 순서입니다.")).toBeAttached();
      await page.goBack();
      await expectSpot(page, before);
      await expect(list(page).getByText("지도 가운데에서 가까운 순서입니다.")).toBeAttached();
      await expect(chip(page)).toHaveCount(0);
    });

    test(`${width}px 겹친 충전소에서 고른 상세를 닫으면 고르던 풍선으로 돌아간다`, async ({ page }) => {
      const twins = [stations[0], { ...stations[1], longitude: stations[0].longitude, latitude: stations[0].latitude }];
      await page.setViewportSize({ width, height: 844 });
      await open(page, { map: () => ({ counts: counts(twins), items: twins, nearest: twins }) });
      const picker = page.getByRole("region", { name: "겹친 충전소 고르기" }), name = "나래호텔 주차장";
      await page.getByRole("button", { name: /묶음, 눌러 고르기/ }).click({ timeout: 15_000 });
      const before = await still(page);
      for (const by of ["뒤로", "X"]) {
        await picker.getByRole("button", { name }).click();
        await expect(detail(page, name)).toBeVisible();
        await expect(picker).toHaveCount(0);
        if (by === "뒤로") await page.goBack(); else await detail(page, name).getByRole("button", { name: "닫기", exact: true }).click();
        await expect(detail(page, name)).toHaveCount(0);
        await expect(picker.getByRole("button", { name })).toBeFocused();
        await expectSpot(page, before);
        await expect.poll(() => trailLayers(page)).toBe(1);
      }
      await page.goBack();
      await expect(picker).toHaveCount(0);
      await expectSpot(page, before);
      expect(await trailLayers(page)).toBe(0);
    });
  }

  test("휴대폰: 검색 결과에서 연 상세를 닫으면 결과와 직전 지도로 함께 돌아가고, 한 번 더 누르면 검색이 닫힌다", async ({ page }) => {
    const before = await openMap(page, 390);
    await page.getByRole("searchbox").fill("다온");
    await searchResults(page).getByRole("button", { name: /다온빌딩/ }).click();
    await expect(detail(page, "다온빌딩")).toBeVisible();
    expect((await still(page)).lng).not.toBeCloseTo(before.lng, 4);
    await page.goBack();
    await expect(detail(page, "다온빌딩")).toHaveCount(0);
    await expect(searchResults(page).getByRole("button", { name: /다온빌딩/ })).toBeFocused();
    await expectSpot(page, before);
    await page.keyboard.press("Enter");
    await expect(detail(page, "다온빌딩")).toBeVisible();
    await still(page);
    await detail(page, "다온빌딩").getByRole("button", { name: "닫기", exact: true }).click();
    await expect(detail(page, "다온빌딩")).toHaveCount(0);
    await expectSpot(page, before);
    await expect.poll(() => trailLayers(page)).toBe(1);
    await page.goBack();
    await expect(searchResults(page)).toHaveCount(0);
    await expect(chip(page)).toHaveCount(0);
    await expect.poll(() => trailLayers(page)).toBe(0);
    await expectSpot(page, before);
  });

  test("PC: 검색 결과에서 연 상세를 닫으면 지도도 돌아가고, 다음에는 검색이 닫힌다", async ({ page }) => {
    const before = await openMap(page, 1440);
    await page.getByRole("searchbox").fill("다온");
    await searchResults(page).getByRole("button", { name: /다온빌딩/ }).click();
    await still(page);
    await page.goBack();
    await expect(detail(page, "다온빌딩")).toHaveCount(0);
    await expectSpot(page, before);
    await expect(searchResults(page)).toBeVisible();
    await page.goBack();
    await expect(searchResults(page)).toHaveCount(0);
    await expect.poll(() => trailLayers(page)).toBe(0);
  });

  test("휴대폰: 펼친 목록에서 연 상세를 닫으면 같은 줄과 직전 지도로, 다음에는 보통 목록으로 간다", async ({ page }) => {
    const before = await openMap(page, 390);
    const names = await rowNames(page);
    await list(page).getByRole("button", { name: "목록 크게 보기" }).click();
    const row = list(page).getByRole("button", { name: /라온문화회관/ });
    await row.click();
    await expect(detail(page, "라온문화회관")).toBeVisible();
    await still(page);
    await page.goBack();
    await expect(detail(page, "라온문화회관")).toHaveCount(0);
    await expect(list(page)).toHaveAttribute("data-expanded", "true");
    await expect(row).toBeFocused();
    await expectSpot(page, before);
    await expect.poll(() => rowNames(page)).toEqual(names);
    await page.goBack();
    await expect(list(page)).toHaveAttribute("data-expanded", "false");
    await expect.poll(() => trailLayers(page)).toBe(0);
  });

  test("손으로 옮긴 지도, 다시 누른 충전소, 주소로 연 충전소는 돌아갈 자리를 만들지 않는다", async ({ page }) => {
    await openMap(page, 1440);
    await page.getByRole("button", { name: "확대", exact: true }).click();
    await still(page);
    await expect(chip(page)).toHaveCount(0);
    const row = list(page).getByRole("button", { name: /다온빌딩/ });
    for (let i = 0; i < 3; i++) { await row.click(); await still(page); }
    expect(await trailLayers(page)).toBe(1);
    await page.goto("/?station=C03");
    await expect(detail(page, "다온빌딩")).toBeVisible();
    await expect(page.locator('.ev-pin[aria-pressed="true"]')).toBeVisible({ timeout: 15_000 });
    await expect.poll(async () => Math.abs((await middle(page)).lng - 126.9822), { timeout: 15_000 }).toBeLessThan(1e-4);
    await expect(chip(page)).toHaveCount(0);
  });

  test("상세를 연 채 다른 충전소로 바꿔도 한 번에 닫고 첫 충전소를 누르기 전 지도로 간다", async ({ page }) => {
    const before = await openMap(page, 1440);
    for (const name of ["다온빌딩", "라온문화회관", "나래호텔 주차장"]) {
      await list(page).getByRole("button", { name: new RegExp(name) }).click();
      await expect(detail(page, name)).toBeVisible();
      await still(page);
    }
    await page.goBack();
    await expect(page.locator('[data-slot="detail-sheet"]')).toHaveCount(0);
    await expectSpot(page, before);
    await expect(chip(page)).toHaveCount(0);
    expect(await trailLayers(page)).toBe(0);
  });

  test("내 위치를 찾는 동안 검색하면 지도를 옮기지 않아 뒤로 가기 한 번에 검색이 닫힌다", async ({ page }) => {
    await page.addInitScript(() => Object.defineProperty(navigator, "geolocation", { value: {
      getCurrentPosition: (done: (value: unknown) => void) => { (window as unknown as { arrive: () => void }).arrive = () => done({ coords: { longitude: 127.1, latitude: 37.5, accuracy: 10 }, timestamp: Date.now() }); },
      watchPosition: () => 1, clearWatch: () => {},
    } }));
    const before = await openMap(page, 390);
    await locate(page).click();
    await page.getByRole("searchbox", { name: "충전소 찾기" }).fill("가온");
    await expect(searchResults(page)).toBeVisible();
    await page.evaluate(() => (window as unknown as { arrive: () => void }).arrive());
    await expectSpot(page, before);
    await expect(chip(page)).toHaveCount(0);
    await page.goBack();
    await expect(searchResults(page)).toHaveCount(0);
    expect(await trailLayers(page)).toBe(0);
  });

  test("상세를 연 채 내 위치로 옮기면 지도부터 돌아가고, 다른 충전소로 바꾸면 그 단계를 치운다", async ({ page, context }) => {
    await context.grantPermissions(["geolocation"]);
    await context.setGeolocation({ longitude: 126.99, latitude: 37.565 });
    const before = await openMap(page, 1440);
    const mine = page.locator(".user-location-marker"), row = (name: RegExp) => list(page).getByRole("button", { name });
    await row(/다온빌딩/).click();
    const opened = await still(page);
    await locate(page).click();
    await expect(chip(page)).toBeVisible();
    await expect(mine).toBeVisible();
    await chip(page).click();
    await expectSpot(page, opened);
    await expect(detail(page, "다온빌딩")).toBeVisible();
    await expect(mine).toHaveCount(0);
    await locate(page).click();
    await expect(chip(page)).toBeVisible();
    await row(/라온문화회관/).click();
    await expect(detail(page, "라온문화회관")).toBeVisible();
    await expect(chip(page)).toHaveCount(0);
    await expect(mine).toBeAttached();
    await expect.poll(async () => Math.abs((await middle(page)).lat - 37.5641)).toBeLessThan(1e-4);
    await page.goBack();
    await expect(page.locator('[data-slot="detail-sheet"]')).toHaveCount(0);
    await expectSpot(page, before);
    expect(await trailLayers(page)).toBe(0);
  });

  for (const [width, height] of [[390, 844], [320, 568], [844, 390]] as const) test(`${width}x${height} "이전 위치로"는 왼쪽에 있어 옮겨 간 내 위치와 묶음을 덮지 않는다`, async ({ page, context }) => {
    await context.grantPermissions(["geolocation"]);
    await context.setGeolocation({ longitude: 126.99, latitude: 37.565 });
    await page.setViewportSize({ width, height });
    await open(page, { map: () => ({ counts: { stations: 420, chargers: 900, available: 300 }, items: [], clusters: [{ longitude: 126.99, latitude: 37.565, count: 420 }] }) });
    const group = page.getByRole("button", { name: /묶음, 눌러 확대/ }), mine = page.locator(".user-location-marker");
    await expect(group).toBeVisible({ timeout: 15_000 });
    const clear = async (mark: Locator) => {
      await expect(chip(page)).toBeVisible();
      await still(page);
      const a = (await chip(page).boundingBox())!, b = (await mark.boundingBox())!;
      expect(a.x + a.width <= b.x || b.x + b.width <= a.x || a.y + a.height <= b.y || b.y + b.height <= a.y, JSON.stringify({ a, b })).toBe(true);
      expect(await chip(page).evaluate(button => button.getBoundingClientRect().left - button.parentElement!.getBoundingClientRect().left)).toBeLessThan(1);
    };
    await group.click();
    await clear(group);
    await page.goBack();
    await expect(chip(page)).toHaveCount(0);
    await still(page);
    await locate(page).click();
    await expect(mine).toBeVisible();
    await clear(mine);
  });

  test("주소로 연 상세에서 내 위치로 옮긴 뒤 닫으면 남긴 단계도 함께 치운다", async ({ page, context }) => {
    await context.grantPermissions(["geolocation"]);
    await context.setGeolocation({ longitude: 126.99, latitude: 37.565 });
    await page.setViewportSize({ width: 1440, height: 900 });
    await open(page, {}, "/?station=C03");
    await expect(detail(page, "다온빌딩")).toBeVisible();
    await expect(page.locator('.ev-pin[aria-pressed="true"]')).toBeVisible({ timeout: 15_000 });
    await expect.poll(async () => Math.abs((await middle(page)).lng - 126.9822), { timeout: 15_000 }).toBeLessThan(1e-4);
    const arrived = await still(page);
    await locate(page).click();
    await expect(chip(page)).toBeVisible();
    await still(page);
    await detail(page, "다온빌딩").getByRole("button", { name: "닫기", exact: true }).click();
    await expect(page.locator('[data-slot="detail-sheet"]')).toHaveCount(0);
    await expect(chip(page)).toHaveCount(0);
    await expectSpot(page, arrived);
    expect(await trailLayers(page)).toBe(0);
  });

  test("상세를 연 채 새로 고치면 돌아갈 자리는 버리고 상세만 닫는다", async ({ page }) => {
    await openMap(page, 390);
    await list(page).getByRole("button", { name: /다온빌딩/ }).click();
    await still(page);
    await page.reload();
    await expect(detail(page, "다온빌딩")).toBeVisible();
    await expect.poll(() => trailLayers(page)).toBe(1);
    await page.goBack();
    await expect(detail(page, "다온빌딩")).toHaveCount(0);
    await expect(page).toHaveURL(/\/$/);
    await expect(chip(page)).toHaveCount(0);
    expect(await trailLayers(page)).toBe(0);
  });
});

for (const width of [390, 1440]) test(`${width}px 업데이트 시각 풍선은 뒤로 가기로 그것만 닫힌다`, async ({ page }) => {
  await openMap(page, width);
  const note = page.getByText(/대기 상태 .*에 받음/);
  await list(page).getByLabel("대기 상태 업데이트 시각").click();
  await expect(note).toBeVisible();
  await page.goBack();
  await expect(note).toHaveCount(0);
  await expect(list(page)).toBeVisible();
  await list(page).getByRole("button", { name: /가온 공영주차장/ }).click();
  await detail(page).getByLabel("대기 상태 업데이트 시각").click();
  await expect(note).toBeVisible();
  await page.goBack();
  await expect(note).toHaveCount(0);
  await expect(detail(page)).toBeVisible();
});

test("펼친 목록에서 상세를 열고 화면을 돌렸다 와도 뒤로 가기 한 번에 상세가 닫힌다", async ({ page }) => {
  await openMap(page, 390);
  await list(page).getByRole("button", { name: "목록 크게 보기" }).click();
  await list(page).getByRole("button", { name: /가온 공영주차장/ }).click();
  await expect(detail(page)).toBeVisible();
  await page.setViewportSize({ width: 844, height: 390 });
  await expect(detail(page)).toHaveAttribute("data-docked", "true");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(detail(page)).toHaveAttribute("data-docked", "false");
  await page.goBack();
  await expect(detail(page)).toHaveCount(0);
  await expect(list(page)).toHaveAttribute("data-expanded", "false");
});

test("Escape는 뒤로 가기처럼 검색 결과, 펼친 목록을 하나씩 닫는다", async ({ page }) => {
  await openMap(page, 390);
  await list(page).getByRole("button", { name: "목록 크게 보기" }).click();
  await page.getByRole("searchbox").fill("다온");
  const found = searchResults(page).getByRole("button", { name: /다온빌딩/ });
  await found.focus();
  await page.keyboard.press("Escape");
  await expect(searchResults(page)).toHaveCount(0);
  await expect(page.getByRole("searchbox")).toHaveValue("");
  const shown = page.locator(".kt-map-shell-list");
  await expect(shown).toHaveAttribute("data-expanded", "true");
  await page.keyboard.press("Escape");
  await expect(shown).toHaveAttribute("data-expanded", "false");
});

test("돌아가는 도중 다른 충전소를 열어도 닫으면 처음 보던 지도로 간다", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  const before = await openMap(page, 1440);
  await list(page).getByRole("button", { name: /다온빌딩/ }).click();
  await still(page);
  // 돌아가는 시간이 짧으므로 닫기, 움직임 확인, 다시 누르기를 화면 안에서 잇는다.
  const row = await list(page).getByRole("button", { name: /라온문화회관/ }).elementHandle();
  const moving = await detail(page, "다온빌딩").getByRole("button", { name: "닫기", exact: true }).evaluate(async (close: HTMLElement, next) => {
    const map = (document.querySelector(".maplibregl-map") as unknown as { _maplibreMap: { isMoving(): boolean } })._maplibreMap;
    close.click();
    const until = performance.now() + 5_000;
    while (!map.isMoving() && performance.now() < until) await new Promise(requestAnimationFrame);
    const seen = map.isMoving();
    (next as HTMLElement).click();
    return seen;
  }, row);
  expect(moving).toBe(true);
  await expect(detail(page, "라온문화회관")).toBeVisible();
  await still(page);
  await page.goBack();
  await expect(detail(page, "라온문화회관")).toHaveCount(0);
  await expectSpot(page, before);
});
