import { expect, test, type Page } from "@playwright/test";
import type { Map as MapLibreMap } from "maplibre-gl";
import { trailLayers } from "./back-records";
import { isolatePublicFuel, topBarOf } from "./public-fuel-isolation";

/**
 * 뒤로 가기는 마지막에 연 것 하나만 닫고, 앱이 옮긴 지도는 직전 자리로 되돌린다.
 * 새 창이나 지도를 옮기는 기능을 더하면 docs의 뒤로가기 표와 함께 여기에 사례를 더한다.
 */
test.skip(process.env.E2E_PUBLIC_FUEL !== "true", "공개 유가 전용 시나리오");

const at = "2026-12-07T00:00:00Z";
const start = { longitude: 126.98, latitude: 37.57 };
const place = (id: number, name: string, longitude: number, latitude: number, price: number) => ({
  id, kind: "fuel_station", source: "opinet_browser", name, address: `서울 종로구 시험길 ${id}`, longitude, latitude, line_names: [], facilities: [], updated_at: at,
  prices: ["B027", "D047"].map(product_code => ({ product_code, price, observed_at: at })),
});
const near = place(1, "가까운주유소", 126.984, 37.573, 1600), far = place(2, "먼주유소", 127.004, 37.582, 1500);
/** 가장 크게 봐도 겹치는 두 곳. */
const twins = [place(3, "겹친주유소하나", 126.977, 37.568, 1700), place(4, "겹친주유소둘", 126.977, 37.568, 1710)];

type MapElement = HTMLElement & { _maplibreMap: MapLibreMap };
type View = { longitude: number; latitude: number; zoom: number };
const mapOf = (page: Page) => page.locator(".maplibregl-map");
const listOf = (page: Page) => page.getByRole("region", { name: "주유소 목록", exact: true });
const detailOf = (page: Page) => page.locator(".transport-map-detail");
const chipOf = (page: Page) => page.getByRole("button", { name: "이전 위치로", exact: true });
const markerOf = (page: Page, name: string) => page.locator(".maplibregl-marker").and(page.getByRole("button", { name: new RegExp(name) }));

/** 지도가 멈춘 뒤의 자리. */
async function view(page: Page): Promise<View> {
  let last = "";
  await expect.poll(async () => {
    const now = JSON.stringify(await mapOf(page).evaluate(el => {
      const map = (el as MapElement)._maplibreMap, { lng, lat } = map.getCenter();
      return { longitude: lng, latitude: lat, zoom: map.getZoom(), moving: map.isMoving() };
    }));
    const still = now === last && now.includes('"moving":false');
    last = now;
    return still;
  }, { intervals: [120] }).toBe(true);
  return JSON.parse(last) as View;
}
async function expectView(page: Page, want: View) {
  const now = await view(page);
  expect(Math.abs(now.longitude - want.longitude)).toBeLessThan(2e-4);
  expect(Math.abs(now.latitude - want.latitude)).toBeLessThan(2e-4);
  expect(now.zoom).toBeCloseTo(want.zoom, 2);
}
const differs = (a: View, b: View) => Math.hypot(a.longitude - b.longitude, a.latitude - b.latitude) > 1e-3 || Math.abs(a.zoom - b.zoom) > .1;

async function open(page: Page, width: number, places = [near, far]) {
  await page.setViewportSize({ width, height: width < 700 ? 844 : 900 });
  await isolatePublicFuel(page);
  await page.addInitScript(position => {
    const coords = { ...position, accuracy: 10 };
    Object.defineProperty(navigator, "geolocation", { value: {
      getCurrentPosition: (done: (value: unknown) => void) => setTimeout(() => done({ coords, timestamp: Date.now() }), 10),
      watchPosition: () => 1, clearWatch: () => {},
    } });
  }, { longitude: 127.03, latitude: 37.55 });
  await page.route("**/api/public/fuel/places?*", route => {
    const query = new URL(route.request().url()).searchParams;
    const zoom = Number(query.get("zoom"));
    // 넓게 보면 지역 카드, 중간에는 묶음, 가까이 보면 주유소다.
    if (zoom < 11) return route.fulfill({ json: { items: [], total: 213, clustered: true, truncated: false, available_sources: ["opinet_browser"], fuel_statistics: [], fuel_prices_stale: false,
      clusters: zoom < 9 ? [] : [{ ...start, count: 213, kind_counts: { fuel_station: 213 } }],
      fuel_regions: zoom < 9 ? [{ scope: "sido", region_key: "11", label: "서울", product_code: "B027", average_price: 1700, station_count: 213, longitude: 127.02, latitude: 37.55 }] : [] } });
    const inside = places.filter(({ longitude, latitude }) => longitude >= Number(query.get("min_lon")) && longitude <= Number(query.get("max_lon"))
      && latitude >= Number(query.get("min_lat")) && latitude <= Number(query.get("max_lat")));
    return route.fulfill({ json: { items: inside, total: inside.length, clustered: false, available_sources: ["opinet_browser"], clusters: [], fuel_statistics: [], fuel_prices_stale: false } });
  });
  await page.route("**/api/public/fuel/area-catalog", route => route.fulfill({ json: { items: [
    { sido_value: "서울", sido_name: "서울", sigungu: [{ sigungu_value: "종로구", sigungu_name: "종로구", station_count: 20, bounds: [126.95, 37.57, 127.02, 37.6] }] },
  ] } }));
  await page.route("**/api/public/fuel/nearby", route => {
    const { product_code } = route.request().postDataJSON() as { product_code: string };
    const ranked = [...places].sort((a, b) => a.prices[0].price - b.prices[0].price).map(({ id, name, address, longitude, latitude, prices }) =>
      ({ station_key: String(id), name, address, longitude, latitude, price: prices[0].price, distance_m: 500, is_kpetro: false }));
    return route.fulfill({ json: { search_area: "viewport", collection: { status: "ready", stale: false },
      products: [{ product_code, product_name: "휘발유", station_count: ranked.length, ranked_stations: ranked }] } });
  });
  await page.route("**/api/public/fuel/stations/*/price-history?*", route => route.fulfill({ json: {
    station_id: 1, source: "opinet_browser", window: { from_at: at, to_at: at }, items: [], latest_prices: [], next_cursor: null } }));
  await page.route("**/api/public/fuel/price-distribution?*", route => route.fulfill({ status: 404, json: {} }));
  await page.goto(`/?latitude=${start.latitude}&longitude=${start.longitude}&product=B027`);
  await expect(row(page, far.name)).toBeVisible();
  await expect.poll(() => mapOf(page).evaluate(el => Boolean((el as Partial<MapElement>)._maplibreMap))).toBe(true);
  return view(page);
}
const row = (page: Page, name: string) => listOf(page).getByRole("button", { name: new RegExp(`^\\d+위\\s*${name}`) });
const goTo = (page: Page, name: string) => listOf(page).getByRole("button", { name: `${name} 지도 위치로 이동`, exact: true });
async function toJongno(page: Page) {
  await topBarOf(page).getByRole("button", { name: /지역 이동/ }).click();
  const dialog = page.getByRole("dialog", { name: /지역 이동/ });
  if (!await dialog.getByRole("radio", { name: "종로구" }).count()) await dialog.getByText("서울", { exact: true }).click();
  await dialog.getByRole("radio", { name: "종로구" }).check();
  await dialog.getByRole("button", { name: "서울 종로구 지역으로 이동" }).click();
  await expect(dialog).toHaveCount(0);
}
async function drag(page: Page) {
  // 상세를 옆에 둔 화면에서 지도를 직접 끈다.
  const box = (await mapOf(page).boundingBox())!;
  await page.mouse.move(box.x + box.width - 200, box.y + 300);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width - 340, box.y + 380, { steps: 8 });
  await page.waitForTimeout(200);
  await page.mouse.up();
}
/** 내 위치를 `arrive`까지 늦춘다. */
const holdPosition = (page: Page) => page.evaluate(() => {
  const geolocation = navigator.geolocation as unknown as { getCurrentPosition: (done: (value: unknown) => void) => void };
  geolocation.getCurrentPosition = done => { (window as unknown as { arrive: () => void }).arrive = () => done({ coords: { longitude: 127.03, latitude: 37.55, accuracy: 10 }, timestamp: Date.now() }); };
});
async function arrive(page: Page) {
  await page.evaluate(() => (window as unknown as { arrive: () => void }).arrive());
  await expect(page.locator(".user-location-marker")).toBeAttached();
}
const leavesPage = async (page: Page) => { await expect.poll(() => trailLayers(page)).toBe(0); await page.goBack(); expect(page.url()).toBe("about:blank"); };

test("이미 그 자리면 다시 눌러도 뒤로 가기가 헛돌지 않는다", async ({ page }) => {
  const before = await open(page, 1440);
  for (const name of [far.name, far.name]) { await goTo(page, name).click(); await view(page); }
  await page.goBack();
  await expectView(page, before);
  await leavesPage(page);
});

test("상세를 연 동안 '이전 위치로'는 그 상세에서 옮긴 자리로만 돌아간다", async ({ page }) => {
  const before = await open(page, 1440);
  await row(page, near.name).click();
  await expect(detailOf(page)).toContainText(near.name);
  await detailOf(page).getByRole("button", { name: "지도 위치로 이동" }).click();
  await view(page);
  await row(page, far.name).click();
  await expect(detailOf(page)).toContainText(far.name);
  await expect(chipOf(page)).toHaveCount(0);
  await page.goBack();
  await expect(detailOf(page)).toHaveCount(0);
  await expect(chipOf(page)).toBeVisible();
  await page.goBack();
  await expect(detailOf(page)).toContainText(near.name);
  await page.goBack();
  await expectView(page, before);
  await leavesPage(page);
});

test("겹친 목록을 지난 뒤 돌아온 다른 상세를 닫아도 그 목록이 다시 열리지 않는다", async ({ page }) => {
  await open(page, 1440, [near, far, ...twins]);
  await row(page, near.name).click();
  await detailOf(page).getByRole("button", { name: "지도 위치로 이동" }).click();
  await view(page);
  const bunch = page.locator(".maplibregl-marker").and(page.getByRole("button", { name: /^(?!.*(가까운|먼)주유소)/ })).first();
  await bunch.click();
  const pick = page.getByRole("button", { name: new RegExp(twins[0].name) }).last();
  await pick.click();
  await expect(detailOf(page)).toContainText(twins[0].name);
  await page.goBack();
  await expect(page.locator(".maplibregl-popup")).toBeVisible();
  await page.goBack();
  await expect(page.locator(".maplibregl-popup")).toHaveCount(0);
  await page.goBack();
  await expect(detailOf(page)).toContainText(near.name);
  await page.goBack();
  await expect(detailOf(page)).toHaveCount(0);
  await expect(page.locator(".maplibregl-popup")).toHaveCount(0);
  await leavesPage(page);
});

test("내 위치를 찾는 동안 연 창은 뒤로 가기 한 번에 닫히고 지도는 그대로다", async ({ page }) => {
  const before = await open(page, 390);
  await holdPosition(page);
  await page.getByRole("button", { name: "내 위치 주변 유가 보기" }).click();
  await topBarOf(page).getByRole("button", { name: /지역 이동/ }).click();
  const dialog = page.getByRole("dialog", { name: /지역 이동/ });
  await expect(dialog).toBeVisible();
  await arrive(page);
  await page.goBack();
  await expect(dialog).toHaveCount(0);
  await expectView(page, before);
  await leavesPage(page);
});

test("내 위치를 찾는 동안 다른 주유소로 바꾸면 지도는 그 주유소를 떠나지 않는다", async ({ page }) => {
  const before = await open(page, 1440);
  await holdPosition(page);
  await row(page, near.name).click();
  await expect(detailOf(page)).toContainText(near.name);
  await page.getByRole("button", { name: "내 위치 주변 유가 보기" }).click();
  await row(page, far.name).click();
  await expect(detailOf(page)).toContainText(far.name);
  await arrive(page);
  await expect(chipOf(page)).toHaveCount(0);
  await page.goBack();
  await expect(detailOf(page)).toHaveCount(0);
  await expectView(page, before);
  await leavesPage(page);
});

test("고른 유종을 팔지 않아 상세가 다시 열리지 않아도 지도는 돌아간다", async ({ page }) => {
  await open(page, 1440);
  await row(page, far.name).click();
  await expect(detailOf(page)).toContainText(far.name);
  await drag(page);
  const opened = await view(page);
  await detailOf(page).getByRole("button", { name: "지도 위치로 이동" }).click();
  await view(page);
  const layers = await trailLayers(page);
  await topBarOf(page).getByRole("button", { name: /^유종·필터/ }).click();
  const menu = page.getByRole("dialog", { name: "유종·필터" });
  await menu.getByRole("checkbox", { name: "LPG", exact: true }).check();
  await menu.getByRole("checkbox", { name: "휘발유", exact: true }).uncheck();
  await page.keyboard.press("Escape");
  await expect(menu).toHaveCount(0);
  await expect.poll(() => trailLayers(page)).toBe(layers);
  await page.goBack();
  await expect.poll(async () => differs(await view(page), opened)).toBe(false);
  await expect(detailOf(page)).toHaveCount(0);
});

test("눕힌 작은 휴대폰에서 '이전 위치로'가 늘어나지 않는다", async ({ page }) => {
  await open(page, 568);
  await page.setViewportSize({ width: 568, height: 320 });
  await goTo(page, far.name).click();
  await view(page);
  const chip = (await chipOf(page).boundingBox())!;
  expect(chip.height).toBeLessThan(56);
  expect(chip.width).toBeGreaterThan(80);
});

for (const text of [100, 200]) test(`낮은 휴대폰에서 글자 ${text}%여도 '이전 위치로'와 '내 위치'가 겹치지 않는다`, async ({ page }) => {
  await open(page, 320);
  await page.setViewportSize({ width: 320, height: 568 });
  await page.evaluate(size => { document.documentElement.style.fontSize = size + "%"; }, text);
  await goTo(page, far.name).click();
  await view(page);
  const chip = (await chipOf(page).boundingBox())!, locate = (await page.getByRole("button", { name: "내 위치 주변 유가 보기" }).boundingBox())!;
  expect(chip.x + chip.width).toBeLessThanOrEqual(locate.x);
  expect(Math.abs(chip.y - locate.y)).toBeLessThan(2);
  const credit = (await page.locator(".maplibregl-ctrl-bottom-right .maplibregl-ctrl-attrib").boundingBox())!;
  expect(credit.x + credit.width).toBeLessThanOrEqual(chip.x);
});

for (const width of [390, 1440]) test.describe(`${width}px`, () => {
  test("목록에서 주유소로 옮긴 지도는 뒤로 가기와 '이전 위치로'로 돌아간다", async ({ page }) => {
    const before = await open(page, width);
    await expect(chipOf(page)).toHaveCount(0);
    await goTo(page, far.name).click();
    expect(differs(await view(page), before)).toBe(true);
    const box = (await chipOf(page).boundingBox())!, top = (await topBarOf(page).boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    if (width < 700) expect(box.y).toBeGreaterThanOrEqual(top.y + top.height);
    // 옮겨 간 주유소의 표식을 덮지 않는다.
    const marker = (await markerOf(page, far.name).boundingBox())!;
    expect(marker.x > box.x + box.width || marker.y > box.y + box.height).toBe(true);
    await page.goBack();
    await expectView(page, before);
    await expect(chipOf(page)).toHaveCount(0);
    await goTo(page, far.name).click();
    await view(page);
    await chipOf(page).click();
    await expectView(page, before);
    await expect(chipOf(page)).toHaveCount(0);
    await leavesPage(page);
  });

  test("상세에서 '지도 위치로 이동'한 뒤에는 지도와 상세가 함께 돌아오고, 상세를 닫으면 누르기 전 지도다", async ({ page }) => {
    const before = await open(page, width);
    await row(page, far.name).click();
    await expect(detailOf(page)).toContainText(far.name);
    const opened = await view(page);
    await detailOf(page).getByRole("button", { name: "지도 위치로 이동", exact: true }).click();
    await expect(detailOf(page)).toHaveCount(0);
    await view(page);
    await page.goBack();
    await expect(detailOf(page)).toContainText(far.name);
    await expectView(page, opened);
    await page.goBack();
    await expect(detailOf(page)).toHaveCount(0);
    await expectView(page, before);
    await leavesPage(page);
  });

  for (const [how, close] of Object.entries({
    "뒤로 가기": (page: Page) => page.goBack(),
    X: (page: Page) => detailOf(page).getByRole("button", { name: "상세 닫기", exact: true }).click(),
    Escape: (page: Page) => page.keyboard.press("Escape"),
  })) test(`상세를 ${how}로 닫으면 누르기 전 지도로 돌아간다. 다른 곳으로 바꿔 봐도 한 번이다`, async ({ page }) => {
    const before = await open(page, width);
    await row(page, far.name).click();
    await expect(detailOf(page)).toContainText(far.name);
    await view(page);
    if (width > 700) {
      await row(page, near.name).click();
      await expect(detailOf(page)).toContainText(near.name);
      await view(page);
      await drag(page);
      expect(differs(await view(page), before)).toBe(true);
    }
    await close(page);
    await expect(detailOf(page)).toHaveCount(0);
    await expectView(page, before);
    await expect(chipOf(page)).toHaveCount(0);
    await leavesPage(page);
  });

  test("지역 이동은 지도와 고른 지역을 함께 되돌린다", async ({ page }) => {
    const before = await open(page, width);
    const release = topBarOf(page).getByRole("button", { name: "서울 종로구 선택 해제" });
    await toJongno(page);
    await expect(release).toBeVisible();
    expect(differs(await view(page), before)).toBe(true);
    await page.goBack();
    await expectView(page, before);
    await expect(release).toHaveCount(0);
    await leavesPage(page);
  });

  test("내 위치로 옮긴 뒤 돌아오고, 여러 번 옮기면 하나씩 돌아온다", async ({ page }) => {
    const before = await open(page, width);
    await goTo(page, far.name).click();
    const second = await view(page);
    await page.getByRole("button", { name: "내 위치 주변 유가 보기" }).click();
    await expect.poll(async () => differs(await view(page), second)).toBe(true);
    await page.goBack();
    await expectView(page, second);
    await page.goBack();
    await expectView(page, before);
    await leavesPage(page);
  });

  test("묶음과 지역 카드로 확대한 지도는 누르기 전 자리와 확대로 돌아간다", async ({ page }) => {
    await open(page, width);
    for (const [zoom, name] of [[10, /213/], [7, /서울.*평균|평균.*서울|서울/]] as const) {
      await mapOf(page).evaluate((el, zoom) => (el as MapElement)._maplibreMap.jumpTo({ zoom }), zoom);
      const target = page.locator(".maplibregl-marker").and(page.getByRole("button", { name })).first();
      await expect(target).toBeVisible();
      const before = await view(page);
      await target.click();
      await expect.poll(async () => (await view(page)).zoom - before.zoom).toBeGreaterThan(.5);
      await page.goBack();
      await expectView(page, before);
    }
    await leavesPage(page);
  });

  test("겹친 주유소에서 연 상세를 닫으면 겹친 목록으로 돌아간다", async ({ page }) => {
    await open(page, width, [...twins, far]);
    const picker = page.getByRole("region", { name: "겹친 장소 선택" });
    await page.getByRole("button", { name: "2곳 묶음 — 겹친 장소 선택" }).click();
    await picker.getByRole("button", { name: new RegExp(twins[1].name) }).click();
    await expect(detailOf(page)).toContainText(twins[1].name);
    await expect(picker).toHaveCount(0);
    await page.goBack();
    await expect(detailOf(page)).toHaveCount(0);
    await expect(picker).toBeVisible();
    await page.goBack();
    await expect(picker).toHaveCount(0);
  });
});

test("390px 상세를 연 채 지역을 옮기면 뒤로 가기로 지도와 상세가 함께 돌아온다", async ({ page }) => {
  const before = await open(page, 390);
  await row(page, far.name).click();
  await expect(detailOf(page)).toContainText(far.name);
  const opened = await view(page);
  await toJongno(page);
  await expect(detailOf(page)).toHaveCount(0);
  await view(page);
  await page.goBack();
  await expect(detailOf(page)).toContainText(far.name);
  await expectView(page, opened);
  await page.goBack();
  await expect(detailOf(page)).toHaveCount(0);
  await expectView(page, before);
  await leavesPage(page);
});

test("1440px 상세를 연 채 옮긴 지도는 상세보다 먼저 돌아오고, 상세를 닫으면 남긴 자리도 사라진다", async ({ page }) => {
  const before = await open(page, 1440);
  await row(page, far.name).click();
  const opened = await view(page);
  const locate = page.getByRole("button", { name: "내 위치 주변 유가 보기" });
  await locate.click();
  await expect.poll(async () => differs(await view(page), opened)).toBe(true);
  await page.goBack();
  await expect(detailOf(page)).toContainText(far.name);
  await expectView(page, opened);
  await locate.click();
  await expect(chipOf(page)).toBeVisible();
  await view(page);
  await detailOf(page).getByRole("button", { name: "상세 닫기", exact: true }).click();
  await expectView(page, before);
  await expect(chipOf(page)).toHaveCount(0);
  await leavesPage(page);
});

test("1440px 상세를 연 채 옮긴 뒤 다른 주유소를 고르면 남긴 자리는 버리고, 닫으면 처음 자리로 돌아간다", async ({ page }) => {
  const before = await open(page, 1440);
  await row(page, far.name).click();
  const opened = await view(page);
  await page.getByRole("button", { name: "내 위치 주변 유가 보기" }).click();
  await expect.poll(async () => differs(await view(page), opened)).toBe(true);
  await expect(chipOf(page)).toBeVisible();
  await row(page, near.name).click();
  await expect(detailOf(page)).toContainText(near.name);
  await expect(chipOf(page)).toHaveCount(0);
  await view(page);
  await page.goBack();
  await expect(detailOf(page)).toHaveCount(0);
  await expectView(page, before);
  await leavesPage(page);
});
