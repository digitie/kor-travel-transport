import { expect, test, type Page } from "@playwright/test";
import type { Map as MapLibreMap } from "maplibre-gl";
import { isolatePublicFuel, topBarOf } from "./public-fuel-isolation";

// 상세와 목록이 지도를 가린 만큼 지도의 여백을 두는지, 고른 주유소가 보이는 부분에 놓이는지 확인한다.
test.skip(process.env.E2E_PUBLIC_FUEL !== "true", "공개 유가 전용 시나리오");

const generated = "2026-12-07T00:00:00Z";
const AT = { longitude: 126.978, latitude: 37.5665 };
/** 옆에 뜬 상세 카드가 지도의 왼쪽을 가린 너비. */
const CARD = 406;
type MapElement = HTMLElement & { _maplibreMap: MapLibreMap };
const station = { id: 7, kind: "fuel_station", source: "opinet_browser", name: "여백시험주유소", brand_code: "SKE", brand_name: "SK에너지", ...AT,
  address: "서울 중구", phone: null, line_names: [], facilities: [], updated_at: generated,
  prices: [{ product_code: "B027", price: 1819, observed_at: generated }] };
const comparison = { scope: "sigungu", label: "서울 중구", station_count: 29, minimum_price: 1700, average_price: 1883, maximum_price: 2000,
  price: 1819, difference: -64, percentile: 20, grade: "A", grade_label: "저렴해요", sufficient: true };
const mapOf = (page: Page) => page.locator(".maplibregl-map");
const detailOf = (page: Page) => page.getByRole("complementary", { name: "선택 장소 상세" });
const listOf = (page: Page) => page.getByRole("region", { name: "주유소 목록", exact: true });
const markerOf = (page: Page) => page.getByRole("button", { name: /여백시험주유소.*상세 보기/ });
const centerButton = (page: Page) => page.getByRole("button", { name: "여백시험주유소 지도 위치로 이동", exact: true });

type Places = { state: "ok" | "failed" | "pending" };
async function open(page: Page, width: number, height = 844, places: Places = { state: "ok" }) {
  await isolatePublicFuel(page);
  await page.addInitScript(({ longitude, latitude }) => {
    const here = { coords: { longitude: longitude + .004, latitude: latitude + .002, accuracy: 10 }, timestamp: 0 };
    Object.defineProperty(navigator, "geolocation", { value: {
      getCurrentPosition: (done: (position: unknown) => void) => done(here), watchPosition: () => 1, clearWatch: () => undefined,
    } });
  }, AT);
  await page.route("**/api/public/fuel/places?*", route => {
    if (places.state === "pending") return;
    if (places.state === "failed") return route.fulfill({ status: 503, json: {} });
    return route.fulfill({ json: {
      items: [station], total: 1, truncated: false, clustered: false, available_sources: [], fuel_prices_stale: false, fuel_prices_last_refreshed_at: generated,
      fuel_statistics: [{ product_code: "B027", station_count: 29, average_price: 1883, minimum_price: 1819, maximum_price: 1998, price_spread: 179,
        standard_deviation: 40, saving_50l: 3200, cheapest_station_count: 1, generated_at: generated, cheapest_station: { name: "최저", address: "서울" } }],
      fuel_center_sigungu: { sido_value: "서울", sido_name: "서울", sigungu_value: "중구", sigungu_name: "중구", method: "nearest_station", distance_m: 200 },
    } });
  });
  await page.route("**/api/public/fuel/area-catalog", route => route.fulfill({ json: { items: [
    { sido_value: "서울", sido_name: "서울", sigungu: [{ sigungu_value: "종로구", sigungu_name: "종로구", station_count: 20, bounds: [126.95, 37.57, 127.02, 37.6] }] },
  ] } }));
  await page.route("**/api/public/fuel/nearby", route => route.fulfill({ json: {
    search_area: "radius_5km", collection: { status: "ready", stale: false },
    products: [{ product_code: "B027", product_name: "휘발유", station_count: 1, ranked_stations: [{ station_key: "7", name: station.name, address: station.address, ...AT, price: 1819, distance_m: 180 }] }],
  } }));
  await page.route("**/api/public/fuel/price-distribution?*", route => route.fulfill({ json: {
    product_code: "B027", generated_at: generated, update_pending: false, minimum_sample: 3, sido_value: "서울", sigungu_value: "중구", sido_name: "서울", sigungu_name: "중구",
    grade_rule: [{ grade: "A", label: "저렴해요", percentile_below: 30 }], filters_applied: [], sigungu: { ...comparison, bin_width: 50, histogram: [], quantiles: [] },
    sido: { ...comparison, scope: "sido", label: "서울" }, nationwide: { ...comparison, scope: "nationwide", label: "전국" },
    station: { station_id: 7, name: station.name, price: 1819, sells_product: true, products: ["B027"], comparisons: [comparison], product_grades: [{ ...comparison, product_code: "B027" }] },
  } }));
  await page.route("**/api/public/fuel/stations/*/price-history?*", route => route.fulfill({ json: {
    station_id: 7, source: "opinet_browser", window: { from_at: "2026-11-07T00:00:00Z", to_at: generated }, items: [], latest_prices: [], next_cursor: null,
  } }));
  await page.setViewportSize({ width, height });
  await page.goto(`/?longitude=${AT.longitude}&latitude=${AT.latitude}`);
  await expect.poll(() => mapOf(page).evaluate(el => Boolean((el as Partial<MapElement>)._maplibreMap))).toBe(true);
  if (places.state === "ok") await expect(markerOf(page)).toBeVisible();
}

/** 멈춘 지도의 여백과, `at`이 놓인 화면 자리. */
async function settled(page: Page, at = AT) {
  await expect.poll(async () => {
    const moving = () => mapOf(page).evaluate(el => (el as MapElement)._maplibreMap.isMoving());
    if (await moving()) return false;
    await page.waitForTimeout(250);
    return !await moving();
  }).toBe(true);
  return mapOf(page).evaluate((el, { longitude, latitude }) => {
    const map = (el as MapElement)._maplibreMap, box = el.getBoundingClientRect(), point = map.project([longitude, latitude]);
    return { left: map.getPadding().left ?? 0, bottom: map.getPadding().bottom ?? 0, x: point.x, y: point.y, width: box.width, height: box.height, top: box.top };
  }, at);
}

async function toJongno(page: Page) {
  await page.getByRole("button", { name: /지역 이동/ }).first().click();
  const dialog = page.getByRole("dialog", { name: /지역 이동/ });
  if (!await dialog.getByRole("radio", { name: "종로구" }).count()) await dialog.getByText("서울", { exact: true }).click();
  await dialog.getByRole("radio", { name: "종로구" }).check();
  await dialog.getByRole("button", { name: "서울 종로구 지역으로 이동" }).click();
  await expect(dialog).toHaveCount(0);
}

for (const by of ["표식", "목록"] as const) {
  test(`1440px ${by}으로 연 주유소는 상세 카드 오른쪽 가운데에 놓이고, 이어 옮기면 여백이 남지 않는다`, async ({ page }) => {
    await open(page, 1440, 900);
    if (by === "표식") await markerOf(page).click();
    else await listOf(page).getByRole("button", { name: /^1위\s*여백시험주유소/ }).click();
    await expect(detailOf(page)).toBeVisible();
    const opened = await settled(page);
    expect(opened.left).toBe(CARD);
    if (by === "표식") expect(opened.x).toBeCloseTo((CARD + opened.width) / 2, 0);
    else expect(opened.x).toBeGreaterThan(CARD);

    // 상세의 이동 단추는 카드를 닫고 옮긴다. 여백도 함께 사라져야 한다.
    await detailOf(page).getByRole("button", { name: /지도 위치로 이동$/ }).click();
    await expect(detailOf(page)).toHaveCount(0);
    const moved = await settled(page);
    expect(moved.left).toBe(0);
    expect(moved.x).toBeCloseTo(moved.width / 2, 0);

    await page.getByRole("button", { name: "내 위치 주변 유가 보기" }).click();
    await expect(page.getByRole("img", { name: "내 위치" })).toBeVisible();
    const here = await settled(page, { longitude: AT.longitude + .004, latitude: AT.latitude + .002 });
    expect(here.x).toBeCloseTo(here.width / 2, 0);
    expect(here.y).toBeCloseTo(here.height / 2, 0);
  });
}

test("1440px 목록의 위치 이동은 열린 상세를 닫고 주유소를 지도 가운데에 둔다", async ({ page }) => {
  await open(page, 1440, 900);
  await markerOf(page).click();
  await expect(detailOf(page)).toBeVisible();
  // 여는 이동이 끝나기 전에 눌러도 여백이 중간값에 멈추지 않는다.
  await listOf(page).getByRole("button", { name: /지도 위치로 이동$/ }).click();
  await expect(detailOf(page)).toHaveCount(0);
  const moved = await settled(page);
  expect(moved.left).toBe(0);
  expect(moved.x).toBeGreaterThan(moved.width / 2 - 100);
  expect(moved.x).toBeLessThan(moved.width / 2 + 100);
});

test("1440px 표식으로 상세를 연 뒤 지역을 옮기면 그 지역이 카드에 가리지 않는다", async ({ page }) => {
  await open(page, 1440, 900);
  await markerOf(page).click();
  await expect(detailOf(page)).toBeVisible();
  expect((await settled(page)).left).toBe(CARD);
  await toJongno(page);
  await settled(page);
  const west = await settled(page, { longitude: 126.95, latitude: 37.585 }), east = await settled(page, { longitude: 127.02, latitude: 37.585 });
  const covered = await detailOf(page).count() ? CARD : 0;
  expect(west.left).toBe(covered);
  expect(west.x).toBeGreaterThanOrEqual(covered);
  expect(east.x).toBeLessThanOrEqual(east.width);
});

for (const [width, height] of [[320, 568], [360, 640], [390, 844], [600, 900], [768, 1024], [1023, 768]]) {
  test(`${width}px 고른 주유소의 표식과 가격표가 상세 시트 위에 모두 보이고, 닫으면 여백을 거둔다`, async ({ page }) => {
    await open(page, width, height);
    const before = await settled(page);
    await markerOf(page).click();
    await expect(detailOf(page).locator(".fuel-popup-price-summary")).toHaveText("휘 1819원 (A)");
    await settled(page);
    const shown = await page.evaluate(() => {
      const sheet = document.querySelector(".public-fuel-detail-layer > .kt-map-detail")!.getBoundingClientRect();
      const bar = document.querySelector(".public-fuel-top")!.getBoundingClientRect();
      const marker = document.querySelector('.maplibregl-marker [aria-pressed="true"], .maplibregl-marker[aria-pressed="true"]')!;
      const boxes = [marker, ...marker.querySelectorAll("*")].map(node => node.getBoundingClientRect()).filter(box => box.width > 1 && box.height > 1);
      return { sheet: sheet.top, bar: bar.bottom, top: Math.min(...boxes.map(box => box.top)), bottom: Math.max(...boxes.map(box => box.bottom)),
        left: Math.min(...boxes.map(box => box.left)), right: Math.max(...boxes.map(box => box.right)),
        credits: [".maplibregl-ctrl-attrib", ".maplibregl-ctrl-scale"].map(name => {
          const node = document.querySelector(name)!, box = node.getBoundingClientRect();
          return { left: box.left, right: box.right, top: box.top, bottom: box.bottom, cut: node.scrollWidth > node.clientWidth + 1 };
        }) };
    });
    // 출처와 축척은 상세를 열어도 시트 위에 다 보인다.
    for (const part of shown.credits) {
      expect(part.cut).toBe(false);
      expect(part.left).toBeGreaterThanOrEqual(0);
      expect(part.right).toBeLessThanOrEqual(width);
      // 축척은 표식의 옆에 놓일 수 있다. 어느 쪽이든 표식, 가격표와 겹치지 않는다.
      expect(part.top >= shown.bottom || part.right <= shown.left || part.left >= shown.right).toBe(true);
      expect(part.bottom).toBeLessThanOrEqual(shown.sheet);
    }
    expect(shown.bottom).toBeLessThanOrEqual(shown.sheet);
    expect(shown.top).toBeGreaterThanOrEqual(shown.bar);
    expect(shown.left).toBeGreaterThanOrEqual(0);
    expect(shown.right).toBeLessThanOrEqual(width);
    await detailOf(page).getByRole("button", { name: "상세 닫기" }).click();
    await expect(detailOf(page)).toHaveCount(0);
    expect((await settled(page)).bottom).toBeCloseTo(before.bottom, 0);
  });
}

test("제목의 가격과 등급은 폭 360px 미만에서만 16px이고 그 위로는 20px이다", async ({ page }) => {
  await open(page, 390);
  await markerOf(page).click();
  const price = detailOf(page).locator(".fuel-popup-price-summary");
  await expect(price).toHaveText("휘 1819원 (A)");
  for (const [width, size, line] of [[320, "16px", "20.8px"], [359, "16px", "20.8px"], [360, "20px", "26px"], [390, "20px", "26px"]] as const) {
    await page.setViewportSize({ width, height: 844 });
    await expect.poll(() => price.evaluate(node => [getComputedStyle(node).fontSize, getComputedStyle(node).lineHeight]), { message: `${width}px` }).toEqual([size, line]);
  }
});

for (const [state, text] of [["failed", "통계를 불러오지 못했습니다."], ["pending", "통계 조회 중…"]] as const) {
  test(`390px 통계가 ${state === "failed" ? "실패해도" : "오기 전에도"} 지역 가격 분포를 열 수 있다`, async ({ page }) => {
    // 지역은 앞선 조회로 안다. 지역을 모르는 첫 조회에는 열 통계가 없다.
    const places: Places = { state: "ok" };
    await open(page, 390, 844, places);
    const summary = page.getByRole("region", { name: "현재 지도 범위 유가 통계" });
    await expect(summary).toContainText("1,883");
    places.state = state;
    await mapOf(page).evaluate(el => (el as MapElement)._maplibreMap.panBy([260, 0], { duration: 0 }));
    await expect(summary).toContainText(text);
    const button = summary.locator(".public-fuel-summary-values").getByRole("button").first();
    const box = (await button.boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(48);
    await button.click();
    await expect(page.getByRole("dialog")).toBeVisible();
  });
}

for (const width of [768, 1023]) {
  test(`${width}px 목록은 최대 640px인 가운데 시트이고 지도는 그 양옆까지 보인다`, async ({ page }) => {
    await open(page, width, 1024);
    const map = (await mapOf(page).boundingBox())!, list = (await listOf(page).boundingBox())!;
    expect(list.width).toBeCloseTo(640, 0);
    expect(list.x + list.width / 2).toBeCloseTo(width / 2, 0);
    expect(list.y + list.height).toBeCloseTo(1024, 0);
    expect(map.width).toBeCloseTo(width, 0);
    expect(map.y + map.height).toBeCloseTo(1024, 0);
    // 지도의 여백은 시트의 높이를 따르고, 내 위치 단추와 출처는 시트에 가리지 않는다.
    const height = async () => (await listOf(page).boundingBox())!.height;
    expect((await settled(page)).bottom).toBeCloseTo(await height(), 0);
    const above = async () => {
      const top = (await listOf(page).boundingBox())!.y;
      for (const part of [page.getByRole("button", { name: "내 위치 주변 유가 보기" }), mapOf(page).locator(".maplibregl-ctrl-scale")]) {
        const box = (await part.boundingBox())!;
        expect(box.y + box.height).toBeLessThanOrEqual(top);
      }
    };
    await above();
    // 접으면 여백도 줄고, 옮긴 주유소는 시트 위의 가운데에 놓인다.
    await listOf(page).getByRole("button", { name: "목록 접기" }).click();
    await expect.poll(async () => Math.abs((await settled(page)).bottom - await height())).toBeLessThan(1);
    await above();
    await listOf(page).getByRole("button", { name: "목록 펼치기" }).click();
    await centerButton(page).first().click();
    const at = await settled(page);
    expect(at.x).toBeCloseTo(width / 2, 0);
    expect(at.y).toBeLessThan(at.height - at.bottom);
  });
}

type Box = { x: number; y: number; width: number; height: number };
const apart = (a: Box, b: Box) => a.x + a.width <= b.x + .5 || b.x + b.width <= a.x + .5 || a.y + a.height <= b.y + .5 || b.y + b.height <= a.y + .5;
const locateOf = (page: Page) => page.getByRole("button", { name: "내 위치 주변 유가 보기" });

for (const [width, height] of [[320, 568], [320, 640], [360, 640], [390, 844], [568, 320], [667, 375], [768, 1024]]) {
  test(`${width}x${height} 바탕지도 안내의 단추가 상자 안에 다 보이고 목록에 가리지 않는다`, async ({ page }) => {
    await open(page, width, height);
    await page.route("https://api.vworld.kr/req/wmts/**", route => route.abort());
    await page.reload();
    const notice = page.locator('[data-slot="basemap-notice"]');
    await expect(notice).toBeVisible({ timeout: 20_000 });
    await expect(markerOf(page)).toBeVisible();
    const [box, reload] = [(await notice.boundingBox())!, (await notice.getByRole("button", { name: "바탕지도 다시 불러오기" }).boundingBox())!];
    expect(reload.y + reload.height).toBeLessThanOrEqual(box.y + box.height + 1);
    expect(reload.y).toBeGreaterThanOrEqual(box.y);
    expect(await notice.evaluate(node => node.scrollHeight - node.clientHeight)).toBeLessThanOrEqual(1);
    for (const other of [listOf(page), locateOf(page), page.locator(".public-fuel-filter-trigger"), page.getByRole("button", { name: "로그아웃" })]) expect(apart(box, (await other.boundingBox())!)).toBe(true);
    await notice.getByRole("button", { name: "바탕지도 다시 불러오기" }).click();
  });
}

for (const [width, height] of [[320, 568], [320, 640], [360, 640], [390, 844], [1440, 900]]) {
  test(`${width}x${height} 조회 실패의 다시 조회는 48px이고 알림이 내 위치 단추를 덮지 않는다`, async ({ page }) => {
    await open(page, width, height, { state: "failed" });
    await page.route("**/api/public/fuel/nearby", route => route.fulfill({ status: 503, json: {} }));
    let asked = 0;
    page.on("request", request => { if (request.url().includes("/api/public/fuel/places?")) asked++; });
    await page.reload();
    const buttons = page.getByRole("button", { name: "다시 조회", exact: true });
    await expect(buttons).toHaveCount(2, { timeout: 15_000 });
    // 알림이 지도 범위를 바꿔 스스로 다시 조회하지 않는다.
    const before = asked;
    await page.waitForTimeout(4_000);
    expect(asked).toBe(before);
    await expect(buttons).toHaveCount(2);
    for (const button of await buttons.all()) {
      expect(Math.round((await button.boundingBox())!.height)).toBeGreaterThanOrEqual(48);
      expect(await button.evaluate(node => getComputedStyle(node).fontSize)).toBe("14px");
    }
    expect(apart((await page.locator(".map-feedback").filter({ has: buttons }).boundingBox())!, (await locateOf(page).boundingBox())!)).toBe(true);
    await locateOf(page).click({ trial: true });
    // 목록 위로 잘리지 않아 둥근 단추의 네 변 끝까지 다 누를 수 있고, 출처를 덮지 않는다.
    for (const button of await buttons.all()) expect(await button.evaluate(node => {
      const box = node.getBoundingClientRect();
      return [[box.width / 2, 2], [box.width / 2, box.height - 2], [2, box.height / 2], [box.width - 2, box.height / 2]].every(([x, y]) => node.contains(document.elementFromPoint(box.x + x!, box.y + y!)));
    })).toBe(true);
    const failure = (await page.locator(".kt-map-stage-overlays").boundingBox())!;
    expect(failure.height).toBeGreaterThan(0);
    for (const button of await page.locator(".map-failure > button").all())
      expect(apart((await button.boundingBox())!, (await mapOf(page).locator(".maplibregl-ctrl-attrib").boundingBox())!)).toBe(true);
    expect(await page.evaluate(() => {
      const alert = document.querySelector(".map-failure"), credit = document.querySelector(".maplibregl-ctrl-attrib")!.getBoundingClientRect();
      return !alert || alert.getBoundingClientRect().bottom <= credit.top || alert.getBoundingClientRect().right <= credit.left;
    })).toBe(true);
  });
}

test("PC의 초점은 위쪽 단추, 목록, 상세를 지난 뒤 지도로 간다", async ({ page }) => {
  await open(page, 1440, 900);
  const place = () => page.evaluate(() => {
    const at = document.activeElement;
    return at?.closest(".public-fuel-top") ? "도구" : at?.closest(".fuel-station-panel") ? "목록" : at?.closest(".kt-map-workspace") ? "지도" : "밖";
  });
  await page.getByRole("button", { name: /지역 이동/ }).first().focus();
  const order: string[] = [await place()];
  for (let i = 0; i < 40 && order.at(-1) !== "지도"; i++) {
    await page.keyboard.press("Tab");
    const now = await place();
    if (now !== order.at(-1)) order.push(now);
  }
  expect(order).toEqual(["도구", "목록", "지도"]);
});

for (const [width, height] of [[568, 320], [667, 375], [320, 568], [390, 844], [1440, 900]]) {
  test(`${width}x${height} 축척과 출처가 지도 안에 있고 내 위치와 겹치지 않는다`, async ({ page }) => {
    await open(page, width, height);
    const map = (await mapOf(page).boundingBox())!, list = (await listOf(page).boundingBox())!, locate = (await locateOf(page).boundingBox())!;
    const scale = (await mapOf(page).locator(".maplibregl-ctrl-scale").boundingBox())!, credit = (await mapOf(page).locator(".maplibregl-ctrl-attrib").boundingBox())!;
    for (const part of [scale, credit]) {
      expect(part.x).toBeGreaterThanOrEqual(map.x);
      expect(part.x + part.width).toBeLessThanOrEqual(width);
      expect(part.y + part.height).toBeLessThanOrEqual(height);
      expect(apart(part, list)).toBe(true);
      expect(apart(part, locate)).toBe(true);
    }
    expect(apart(scale, credit)).toBe(true);
  });
}

test("지역 이동과 선택 해제의 누르는 자리가 겹치지 않는다", async ({ page }) => {
  await open(page, 390);
  await toJongno(page);
  const clear = topBarOf(page).getByRole("button", { name: "서울 종로구 선택 해제" });
  await expect(clear).toBeVisible();
  const box = (await clear.boundingBox())!;
  expect([box.width, box.height]).toEqual([48, 48]);
  expect(apart(box, (await topBarOf(page).locator(".public-fuel-region-button").boundingBox())!)).toBe(true);
});

test("320x256(400% 확대)에서 칩, 내 위치, 목록이 겹치지 않는다", async ({ page }) => {
  await open(page, 320, 256);
  const top = (await topBarOf(page).boundingBox())!, list = (await listOf(page).boundingBox())!, locate = (await locateOf(page).boundingBox())!;
  expect(list.y).toBeGreaterThanOrEqual(top.y + top.height);
  expect(locate.y).toBeGreaterThanOrEqual(top.y + top.height);
  expect(locate.y + locate.height).toBeLessThanOrEqual(list.y);
  await locateOf(page).click({ trial: true });
  // 줄인 목록도 스크롤해 끝까지 쓸 수 있다.
  await centerButton(page).first().click();
});

/** 글자를 키워도 48px이어야 하는데 더 커진, 아이콘만 있는 단추. */
const wide = (root: Element) => [...root.querySelectorAll<HTMLElement>("button, a, select")]
  .filter(node => node.checkVisibility() && !node.textContent?.trim() && node.querySelector("svg") && !node.classList.contains("fuel-region-stats") && !node.closest(".maplibregl-marker"))
  .map(node => ({ name: node.getAttribute("aria-label"), box: node.getBoundingClientRect() })).filter(({ box }) => box.width > 49 || box.height > 49).map(({ name }) => name);

for (const width of [320, 390, 1440]) test.describe(() => {
  // 터치 화면의 공용 단추는 글자와 함께 커지므로 휴대폰은 터치로 시험한다.
  test.use({ hasTouch: width < 1000, isMobile: width < 1000 });
  test(`${width}px 글자 200%: 상세와 통계의 가격이 잘리거나 단추에 닿지 않고 원 단추는 48px이다`, async ({ page }, testInfo) => {
    await open(page, width);
    await page.addStyleTag({ content: "html { font-size: 200% !important; }" });
    await markerOf(page).click();
    const price = detailOf(page).locator(".fuel-popup-price-summary");
    await expect(price).toHaveText("휘 1819원 (A)");
    const heading = await detailOf(page).evaluate(panel => {
      const range = document.createRange(); range.selectNodeContents(panel.querySelector(".fuel-popup-price-summary")!);
      const right = Math.max(...[...range.getClientRects()].map(rect => rect.right));
      const round = [...panel.querySelectorAll<HTMLElement>('.public-fuel-center-detail, button[aria-label="상세 닫기"]')].map(node => node.getBoundingClientRect());
      return { gap: Math.min(...round.map(box => box.left)) - right, sizes: round.map(box => [Math.round(box.width), Math.round(box.height)]) };
    });
    expect(heading.gap).toBeGreaterThanOrEqual(0);
    expect(heading.sizes).toEqual([[48, 48], [48, 48]]);
    expect(await detailOf(page).evaluate(wide)).toEqual([]);
    await page.screenshot({ path: testInfo.outputPath(`detail-${width}.png`) });
    await detailOf(page).getByRole("button", { name: "상세 닫기" }).click();

    expect(await page.locator("body").evaluate(wide)).toEqual([]);
    await listOf(page).getByRole("button", { name: /가격 통계/ }).first().click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await page.waitForTimeout(600);
    await page.screenshot({ path: testInfo.outputPath(`stats-${width}.png`) });
    expect(await dialog.evaluate(root => [...root.querySelectorAll<HTMLElement>("dd, dt, h2, h3, strong, b, td")]
      .filter(node => node.checkVisibility() && node.clientWidth > 1 && node.scrollWidth > node.clientWidth + 1).map(node => node.outerHTML.slice(0, 120)))).toEqual([]);
    expect(await dialog.evaluate(wide)).toEqual([]);
  });
});

/** 지도의 확대와 중심. */
const viewOf = (page: Page) => mapOf(page).evaluate(el => {
  const map = (el as MapElement)._maplibreMap, center = map.getCenter();
  return { zoom: map.getZoom(), longitude: center.lng, latitude: center.lat };
});

for (const [width, height] of [[320, 568], [360, 640], [390, 844], [768, 1024]]) {
  test(`${width}px 상세를 연 채 지역을 옮기면 상세를 닫고, 닫고 옮긴 때와 똑같이 맞춘다`, async ({ page }) => {
    const west = { longitude: 126.95, latitude: 37.585 }, east = { longitude: 127.02, latitude: 37.585 };
    const spread = async () => (await settled(page, east)).x - (await settled(page, west)).x;
    await open(page, width, height);
    await settled(page);
    await toJongno(page);
    await settled(page);
    const plain = await viewOf(page), plainSpread = await spread();
    await page.reload();
    await expect(markerOf(page)).toBeVisible();
    await markerOf(page).click();
    await expect(detailOf(page).locator(".fuel-popup-price-summary")).toHaveText("휘 1819원 (A)");
    await settled(page);
    await toJongno(page);
    await expect(detailOf(page)).toHaveCount(0);
    await settled(page);
    const moved = await viewOf(page);
    expect(moved.zoom).toBeCloseTo(plain.zoom, 2);
    expect(moved.longitude).toBeCloseTo(plain.longitude, 3);
    expect(moved.latitude).toBeCloseTo(plain.latitude, 3);
    expect(Math.abs(await spread() - plainSpread)).toBeLessThan(2);
    // 초점은 연 단추로 돌아온다. 뒤로 가면 지도와 상세가 함께 돌아오고, 상세를 닫으면 빈 기록이 남지 않는다.
    await expect(page.getByRole("button", { name: /지역 이동/ }).first()).toBeFocused();
    await page.goBack();
    await expect(detailOf(page)).toBeVisible();
    await page.goBack();
    await expect(detailOf(page)).toHaveCount(0);
    await page.goBack();
    expect(page.url()).toBe("about:blank");
  });
}

test("390px 지도를 직접 옮긴 뒤 시트의 높이가 바뀌어도 지도가 고른 주유소로 되돌아가지 않는다", async ({ page }) => {
  await open(page, 390);
  await markerOf(page).click();
  await expect(detailOf(page).locator(".fuel-popup-price-summary")).toHaveText("휘 1819원 (A)");
  const opened = await settled(page);
  const map = (await mapOf(page).boundingBox())!, y = map.y + opened.y + 30;
  await page.mouse.move(200, y);
  await page.mouse.down();
  await page.mouse.move(60, y, { steps: 8 });
  await page.waitForTimeout(200);
  await page.mouse.up();
  const dragged = await settled(page);
  expect(Math.abs(dragged.x - opened.x)).toBeGreaterThan(60);
  for (const height of ["300px", "440px"]) {
    await page.locator(".public-fuel-detail-layer > .kt-map-detail").evaluate((sheet, value) => { sheet.style.height = value; sheet.style.maxHeight = value; }, height);
    await page.waitForTimeout(400);
    const after = await settled(page);
    expect(Math.abs(after.x - dragged.x)).toBeLessThan(2);
    expect(Math.abs(after.y - dragged.y)).toBeLessThan(2);
    expect(Math.abs(after.bottom - dragged.bottom)).toBeGreaterThan(5);
  }
});

for (const [width, height] of [[320, 640], [390, 844], [667, 375]]) test.describe(() => {
  test.use({ hasTouch: true, isMobile: true });
  test(`${width}x${height} 글자 200%: 지역 이름을 두 줄 안에서 읽을 수 있고 위쪽이 시트를 덮지 않는다`, async ({ page }) => {
    await open(page, width, height);
    await page.addStyleTag({ content: "html { font-size: 200% !important; }" });
    for (const moved of [false, true]) {
      if (moved) await toJongno(page);
      const button = topBarOf(page).locator(".public-fuel-region-button"), name = button.locator(".public-fuel-region-name");
      await expect(button).toHaveAccessibleName(/지역 이동/);
      const size = await name.evaluate(node => ({ width: node.clientWidth, height: node.clientHeight, line: parseFloat(getComputedStyle(node).lineHeight) }));
      expect(size.width).toBeGreaterThanOrEqual(90);
      expect(size.height).toBeLessThanOrEqual(size.line * 2 + 2);
      const top = (await topBarOf(page).boundingBox())!, list = (await listOf(page).boundingBox())!;
      expect(apart(top, list)).toBe(true);
    }
  });
});

test("390px 글자 200%: 고른 표식과 가격표가 칩과 시트 사이에 다 보인다", async ({ page }) => {
  await open(page, 390);
  await page.addStyleTag({ content: "html { font-size: 200% !important; }" });
  await settled(page);
  await markerOf(page).click();
  await expect(detailOf(page).locator(".fuel-popup-price-summary")).toHaveText("휘 1819원 (A)");
  await settled(page);
  const marker = await page.locator('.maplibregl-marker [aria-pressed="true"], .maplibregl-marker[aria-pressed="true"]').first().evaluate(node => {
    const boxes = [node, ...node.querySelectorAll("*")].map(part => part.getBoundingClientRect()).filter(box => box.width > 1 && box.height > 1);
    return { top: Math.min(...boxes.map(box => box.top)), bottom: Math.max(...boxes.map(box => box.bottom)) };
  });
  const top = (await topBarOf(page).boundingBox())!, sheet = (await detailOf(page).boundingBox())!;
  expect(marker.top).toBeGreaterThanOrEqual(top.y + top.height);
  expect(marker.bottom).toBeLessThanOrEqual(sheet.y);
});

test("320x256 바탕지도 안내는 칩과 목록 위에 다 보인다", async ({ page }) => {
  await open(page, 320, 256);
  await page.route("https://api.vworld.kr/req/wmts/**", route => route.abort());
  await page.reload();
  const notice = page.locator('[data-slot="basemap-notice"]');
  await expect(notice).toBeVisible({ timeout: 20_000 });
  for (const button of await notice.getByRole("button").all()) {
    const seen = await button.evaluate(node => {
      const box = node.getBoundingClientRect();
      return box.top >= 0 && box.bottom <= innerHeight && node.contains(document.elementFromPoint(box.x + box.width / 2, box.bottom - 4)) && node.contains(document.elementFromPoint(box.x + box.width / 2, box.top + 4));
    });
    expect(seen).toBe(true);
  }
});

for (const [width, height] of [[390, 844], [768, 1024]]) {
  test(`${width}px 휠로 다른 곳을 확대한 뒤 길찾기를 눌러도 지도가 고른 주유소로 되돌아가지 않는다`, async ({ page }) => {
    await open(page, width, height);
    await markerOf(page).click();
    await expect(detailOf(page).locator(".fuel-popup-price-summary")).toHaveText("휘 1819원 (A)");
    await settled(page);
    const map = (await mapOf(page).boundingBox())!, top = (await topBarOf(page).boundingBox())!;
    // 고른 주유소가 화면 밖으로 나가도록 왼쪽 위에서 확대한다.
    await page.mouse.move(map.x + 8, top.y + top.height + 12);
    for (let i = 0; i < 6; i++) { await page.mouse.wheel(0, -400); await page.waitForTimeout(150); }
    const zoomed = await settled(page);
    expect(zoomed.x).toBeGreaterThan(width);
    const sheet = page.locator(".public-fuel-detail-layer > .kt-map-detail");
    await detailOf(page).getByRole("button", { name: /길찾기/ }).click();
    await page.waitForTimeout(400);
    // 길찾기 목록으로 높이가 이미 최대이면 그대로이므로, 줄어드는 때도 함께 본다.
    await sheet.evaluate(node => { node.style.height = "300px"; });
    await page.waitForTimeout(400);
    const after = await settled(page);
    expect(Math.abs(after.bottom - zoomed.bottom)).toBeGreaterThan(5);
    expect(Math.abs(after.x - zoomed.x)).toBeLessThan(2);
    expect(Math.abs(after.y - zoomed.y)).toBeLessThan(2);
  });
}

test("390px 휠로 확대하자마자 목록에서 골라도 주유소가 상세 시트 위에 보인다", async ({ page }) => {
  await open(page, 390);
  // 휠 확대가 끝난 뒤에 상세 시트가 커지게 한다.
  await page.route("**/api/public/fuel/price-distribution?*", async route => { await new Promise(done => setTimeout(done, 700)); await route.fallback(); });
  await settled(page);
  // 주유소를 가격을 받기 전의 시트보다는 위, 받은 뒤의 시트보다는 아래에 둔다.
  const y = 320, map = (await mapOf(page).boundingBox())!;
  await mapOf(page).evaluate((el, { longitude, latitude, y }) => {
    const map = (el as MapElement)._maplibreMap;
    map.jumpTo({ center: [longitude, latitude], zoom: 15 });
    map.panBy([0, map.project([longitude, latitude]).y - y], { animate: false });
  }, { ...AT, y });
  await settled(page);
  await page.mouse.move(map.x + 195, map.y + y);
  for (let i = 0; i < 4; i++) { await page.mouse.wheel(0, -100); await page.waitForTimeout(40); }
  await listOf(page).locator('[data-place-key="fuel_station:7"]').click();
  await expect(detailOf(page).locator(".fuel-popup-price-summary")).toHaveText("휘 1819원 (A)");
  const sheet = page.locator(".public-fuel-detail-layer > .kt-map-detail");
  await expect.poll(async () => (await sheet.boundingBox())!.y).toBeLessThan(map.y + y);
  await settled(page);
  const marker = (await markerOf(page).boundingBox())!;
  expect(marker.y + marker.height).toBeLessThanOrEqual((await sheet.boundingBox())!.y);
});

test.describe(() => {
  test.use({ hasTouch: true, isMobile: true });
  test("320x640 글자 200%: 상세가 목록보다 낮아도 출처와 고른 주유소의 가격표를 덮지 않는다", async ({ page }) => {
    await open(page, 320, 640);
    await page.addStyleTag({ content: "html { font-size: 200% !important; }" });
    await settled(page);
    await markerOf(page).click();
    await expect(detailOf(page).locator(".fuel-popup-price-summary")).toHaveText("휘 1819원 (A)");
    await settled(page);
    const credit = (await mapOf(page).locator(".maplibregl-ctrl-attrib").boundingBox())!;
    for (const sheet of [listOf(page), page.locator(".public-fuel-detail-layer > .kt-map-detail"), topBarOf(page)]) expect(apart(credit, (await sheet.boundingBox())!)).toBe(true);
    await expect(locateOf(page)).toBeHidden();
    await detailOf(page).getByRole("button", { name: "상세 닫기" }).click();
    await expect(locateOf(page)).toBeVisible();
  });
});
