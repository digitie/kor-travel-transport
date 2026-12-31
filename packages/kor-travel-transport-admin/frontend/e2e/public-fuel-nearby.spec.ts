import { expect, test, type Page } from "@playwright/test";
import type { Map as MapLibreMap } from "maplibre-gl";
import { FUEL_PRODUCT_LABELS } from "../lib/transport-presentation";
import { isolatePublicFuel, topBarOf } from "./public-fuel-isolation";

test.skip(process.env.E2E_PUBLIC_FUEL !== "true", "공개 유가 전용 시나리오");

const generated = "2026-12-07T00:00:00Z";
const center = { longitude: 126.9776123, latitude: 37.5523456 };
const flagLabels = {
  open_24h: "'24시' 만", self_only: "'셀프주유' 만", carwash: "'자동세차' 만",
  maintenance: "'경정비' 만", cvs: "'편의점' 만", kpetro: "'품질인증주유소' 만",
};
type RankQuery = typeof center & Partial<Record<keyof typeof flagLabels, boolean>> & {
  product_code: string; search_area: "radius_5km" | "viewport"; offset: number;
  bounds?: { west: number; east: number; south: number; north: number }; brands?: string[]; near_min?: number;
};
type MapElement = HTMLElement & { _maplibreMap: MapLibreMap };
const listOf = (page: Page) => page.getByRole("region", { name: "주유소 목록", exact: true });
const sortOf = (page: Page) => page.getByRole("button", { name: "최저가순", exact: true });
const canvasOf = (page: Page) => page.locator(".maplibregl-map");
const rankRows = (page: Page) => listOf(page).getByRole("button", { name: /^\d+위\s*검증주유소-/ });

// 이름순·거리순·지도 묶음순으로 바꾸면 화면 순서가 달라진다. 같은 가격일 때만 거리가 짧은 곳이 먼저다.
const stations = Array.from({ length: 213 }, (_, i) => ({
  station_key: String(2000 - i), name: `검증주유소-${2000 - i}`, address: `서울 용산구 검증길 ${i + 1}`,
  longitude: center.longitude + (i % 2 ? .0015 : -.001), latitude: center.latitude + .001,
  price: 1500 + Math.floor(i / 2), distance_m: i % 2 ? 850 : 350, is_kpetro: i === 0 || i === 212,
}));

async function setup(page: Page, product = "B027") {
  await isolatePublicFuel(page);
  await page.addInitScript(() => {
    const observeLocation = () => { document.documentElement.dataset.locationRequested = "true"; };
    Object.defineProperty(navigator, "geolocation", { value: { getCurrentPosition: observeLocation, watchPosition: observeLocation } });
    Object.defineProperty(navigator, "share", { value: async (data: ShareData) => {
      document.documentElement.dataset.sharedAddress = data.text;
    } });
  });
  // 개별 장소 조회와 지도 묶음 양쪽 모두 가격 순위 응답과 다르게 둔다.
  await page.route("**/api/public/fuel/places?*", route => {
    const query = new URL(route.request().url()).searchParams;
    if (query.get("cluster") === "false" && query.get("zoom") === "19") {
      const last = stations[stations.length - 1];
      const place = { ...last, id: Number(last.station_key), kind: "fuel_station", source: "opinet_browser",
        line_names: [], facilities: ["셀프", "24시간", "세차"], is_electronic: true, phone: "02-1234-5678", updated_at: generated,
        prices: ["B027", "D047"].map(product_code => ({ product_code, price: last.price, observed_at: generated })) };
      return route.fulfill({ json: { items: [place], total: 1, clustered: false } });
    }
    if (Number(query.get("zoom")) >= 14) {
      const visible = { id: 101, kind: "fuel_station", source: "opinet_browser", name: "지도 표시 지점", ...center,
        address: "서울 용산구", line_names: [], facilities: [], updated_at: generated,
        prices: ["B027", "D047"].map(product_code => ({ product_code, price: 1990, observed_at: generated })) };
      return route.fulfill({ json: { items: [visible], total: 1, clustered: false } });
    }
    return route.fulfill({ json: {
      items: [], total: 213, clustered: true, truncated: false, available_sources: ["opinet_browser"],
      clusters: [{ ...center, count: 213, kind_counts: { fuel_station: 213 } }],
      fuel_statistics: [], fuel_prices_stale: false,
    } });
  });
  await page.route("**/api/public/fuel/stations/*/price-history?*", route => route.fulfill({ json: {
    station_id: Number(stations.at(-1)!.station_key), source: "opinet_browser",
    window: { from_at: "2026-11-07T00:00:00Z", to_at: generated }, items: [], latest_prices: [], next_cursor: null,
  } }));
  await page.route("**/api/public/fuel/price-distribution?*", route => route.fulfill({ status: 404, json: {} }));
  const queries: RankQuery[] = [];
  await page.route("**/api/public/fuel/nearby", route => {
    const q = route.request().postDataJSON() as RankQuery;
    queries.push(q);
    const candidates = q.self_only ? stations.slice(-2) : q.search_area === "viewport" ? stations.slice(-13) : stations;
    return route.fulfill({ json: {
      search_area: q.search_area, collection: { status: "ready", stale: false },
      products: [{ product_code: q.product_code, product_name: FUEL_PRODUCT_LABELS[q.product_code], station_count: candidates.length,
        ranked_stations: candidates.slice(q.offset, q.offset + 100) }],
    } });
  });
  await page.goto(`/?latitude=${center.latitude}&longitude=${center.longitude}&product=${product}`);
  await expect(sortOf(page)).toHaveAttribute("aria-pressed", "true");
  await expect(rankRows(page)).toHaveCount(100);
  // 목록은 지도의 첫 크기 맞춤에서도 채워진다. 지도를 읽는 시험은 지도가 다 열린 뒤에 시작한다.
  await expect.poll(() => canvasOf(page).evaluate(el => Boolean((el as Partial<MapElement>)._maplibreMap))).toBe(true);
  return queries;
}

async function camera(page: Page) {
  return canvasOf(page).evaluate(el => {
    const map = (el as MapElement)._maplibreMap;
    const { lng: longitude, lat: latitude } = map.getCenter();
    const bounds = map.getBounds();
    return { longitude, latitude, zoom: map.getZoom(), moving: map.isMoving(),
      bounds: { west: bounds.getWest(), south: bounds.getSouth(), east: bounds.getEast(), north: bounds.getNorth() } };
  });
}

// MapLibre의 실제 캔버스 크기로 긴 축의 반폭을 맞춘다(512px 기준 Mercator 월드).
async function moveMap(page: Page, edgeMeters: number) {
  return canvasOf(page).evaluate((el, meters) => {
    const map = (el as MapElement)._maplibreMap;
    const { width, height } = el.getBoundingClientRect();
    const center: [number, number] = [126.9812345, 37.5567891];
    const zoom = Math.log2(40075017 * Math.cos(center[1] * Math.PI / 180) * Math.max(width, height) / (512 * 2 * meters));
    map.jumpTo({ center, zoom });
    return map.getCenter().distanceTo(map.getBounds().getNorthEast());
  }, edgeMeters);
}

test("기본 최저가순은 묶음과 독립적으로 끝까지 읽고, 마지막 결과도 원래 상세 맨 위에서 주소를 공유한다", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const queries = await setup(page);
  const list = listOf(page);
  const initial = await camera(page);
  expect(queries.at(-1)).toMatchObject({ product_code: "B027", search_area: "radius_5km", offset: 0 });
  expect(queries.at(-1)!.longitude).toBeCloseTo(initial.longitude, 7);
  expect(queries.at(-1)!.latitude).toBeCloseTo(initial.latitude, 7);
  await expect(list).toContainText("213곳");
  await expect(list.getByRole("button", { name: "목록 접기" })).toHaveAttribute("aria-expanded", "true");
  // 목록 끝까지 스크롤하면 다음 페이지를 자동으로 읽고, 마지막 버튼은 즉시 사라진다.
  const more = list.getByRole("button", { name: /더 보기/ });
  await more.scrollIntoViewIfNeeded();
  await expect(rankRows(page)).toHaveCount(200);
  await more.scrollIntoViewIfNeeded();
  await expect(rankRows(page)).toHaveCount(213);
  await expect(more).toHaveCount(0);
  expect(queries.filter(q => q.offset > 0).map(q => q.offset)).toEqual([100, 200]);
  const labels = await rankRows(page).allTextContents();
  for (const [i, label] of labels.entries()) {
    expect(label).toContain(stations[i].name);
    expect(label).toContain(stations[i].price.toLocaleString("ko-KR"));
    expect(label).toMatch(new RegExp(`${stations[i].distance_m}\\s*m`));
  }

  const last = stations[stations.length - 1];
  await rankRows(page).last().click();
  const detail = page.getByRole("complementary", { name: "선택 장소 상세" });
  await expect(detail).toContainText(last.name);
  await expect(detail.locator(".fuel-popup-price-summary")).toHaveText(`휘 ${last.price}원`);
  await expect(detail.getByRole("region", { name: "최근 30일 주유소 가격" })).toBeVisible();
  const actions = detail.getByRole("group", { name: `${last.name} 주소와 길찾기` });
  await expect(actions).toBeVisible();
  // 주소 동작은 상세 본문의 맨 위, 주유소 정보는 맨 아래다.
  const [actionsBox, historyBox, infoBox] = await Promise.all([actions, detail.getByRole("region", { name: "최근 30일 주유소 가격" }),
    detail.getByRole("region", { name: "주유소 정보" })].map(async target => (await target.boundingBox())!));
  expect(actionsBox.y + actionsBox.height).toBeLessThanOrEqual(historyBox.y);
  expect(historyBox.y + historyBox.height).toBeLessThanOrEqual(infoBox.y);
  await expect(detail.getByText(last.address, { exact: true })).toHaveCount(1);
  await expect(rankRows(page).filter({ has: page.getByRole("img", { name: "품질인증" }) })).toHaveCount(2);
  // 품질인증은 이름 옆 아이콘이고, 누르면 이름이 나온다. 주유소 정보에는 품질인증·전산보고가 함께 있다.
  await detail.getByRole("button", { name: "품질인증 안내" }).click();
  const quality = page.getByRole("dialog", { name: "품질인증" });
  await expect(quality.getByRole("heading", { name: "품질인증" })).toBeVisible();
  await quality.getByRole("button", { name: "안내 닫기" }).click();
  const badges = detail.getByRole("region", { name: "주유소 정보" }).getByRole("list", { name: "주유소 인증" });
  await expect(badges).toContainText("품질인증");
  await expect(badges).toContainText("전산보고");
  await expect(detail.locator(".fuel-cert-badge")).toHaveCount(2);
  await expect(detail.getByRole("button", { name: "주소 안내" })).toHaveCount(0);
  const titleBox = (await detail.locator(".kt-map-detail-header").boundingBox())!;
  const pillBox = (await actions.getByRole("button", { name: "주소 공유", exact: true }).boundingBox())!;
  expect(pillBox.y).toBeGreaterThanOrEqual(titleBox.y + titleBox.height);
  expect(pillBox.y - titleBox.y - titleBox.height).toBeLessThanOrEqual(16);
  for (const name of ["주소 공유", "주소 복사", "길찾기"]) {
    const pill = actions.getByRole("button", { name, exact: true });
    expect((await pill.boundingBox())!.height).toBe(48);
    await expect(pill.locator("svg")).toHaveCount(1);
  }
  await actions.getByRole("button", { name: "주소 공유", exact: true }).click();
  await expect(page.locator("html")).toHaveAttribute("data-shared-address", last.address);
  await actions.getByRole("button", { name: "주소 복사", exact: true }).click();
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe(last.address);
  await actions.getByText("길찾기", { exact: true }).click();
  await expect(actions.locator(".station-routes").getByRole("button", { name: "마이현대", exact: true })).toBeVisible();
  await expect(actions.getByRole("link", { name: "네이버지도" })).toHaveAttribute("href", /^https:\/\/map\.naver\.com\//);
  const coords = `${last.latitude},${last.longitude}`;
  await expect(actions.getByRole("link", { name: "카카오맵" })).toHaveAttribute("href", `https://map.kakao.com/link/to/${encodeURIComponent(last.name)},${coords}`);
  await expect(actions.getByRole("link")).toHaveText(["네이버지도", "카카오맵", "Google 지도"]);
  await detail.getByRole("button", { name: "상세 닫기" }).click();
  await expect(detail).toHaveCount(0);
  await expect(rankRows(page).last()).toBeFocused();
  // 상세 카드의 여백을 돌려놓은 뒤에도 같은 자리다.
  await expect.poll(() => camera(page)).toMatchObject({ moving: false, latitude: expect.closeTo(initial.latitude, 7), longitude: expect.closeTo(initial.longitude, 7), zoom: initial.zoom });
  await expect(page.locator("html")).not.toHaveAttribute("data-location-requested", "true");
});

for (const width of [320, 390]) {
  test(`${width}px 순위 행은 가격 아래 거리를 두고, 위치 이동은 행 옆의 48px 원형 단추다`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await setup(page);
    const row = rankRows(page).first();
    const [name, price, distance] = await Promise.all(["strong", "b", ".distance"].map(async selector => (await row.locator(selector).boundingBox())!));
    expect(distance.y).toBeGreaterThanOrEqual(price.y + price.height - 1);
    expect(Math.abs(distance.x + distance.width - price.x - price.width)).toBeLessThanOrEqual(1);
    expect(name.x + name.width).toBeLessThanOrEqual(price.x);
    const center = listOf(page).getByRole("button", { name: /지도 위치로 이동$/ }).first();
    expect(await center.evaluate(node => getComputedStyle(node).borderTopWidth)).toBe("0px");
    const box = (await center.boundingBox())!;
    expect(box.width).toBeGreaterThanOrEqual(48); expect(box.height).toBeGreaterThanOrEqual(48);
    expect(await center.evaluate(node => getComputedStyle(node).borderRadius)).toBe("50%");
    expect((await center.locator("svg").boundingBox())!.width).toBeCloseTo(20, 0);
    // 행 단추의 왼쪽에 겹치지 않게 따로 있다.
    const whole = (await row.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(whole.x - box.x - box.width).toBeGreaterThanOrEqual(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
}

for (const width of [320, 390, 1440]) {
  test(`${width}px 출처와 축척은 현재 위치 단추와 목록에 가리지 않고 한눈에 보인다`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await setup(page);
    const credit = page.locator(".maplibregl-ctrl-attrib"), scale = page.locator(".maplibregl-ctrl-scale");
    const locate = page.getByRole("button", { name: "내 위치 주변 유가 보기" });
    const box = async (target: typeof credit) => (await target.boundingBox())!;
    await expect(credit.locator(".maplibregl-ctrl-attrib-inner")).toBeVisible();
    await expect(credit).toContainText("브이월드");
    const map = await box(canvasOf(page)), info = await box(credit), bar = await box(scale), here = await box(locate), list = await box(listOf(page));
    const apart = (a: typeof map, b: typeof map) => a.x + a.width <= b.x || b.x + b.width <= a.x || a.y + a.height <= b.y || b.y + b.height <= a.y;
    expect([apart(info, bar), apart(info, here), apart(bar, here), apart(info, list), apart(bar, list), apart(here, list)]).toEqual(Array(6).fill(true));
    for (const part of [info, bar, here]) {
      expect(part.x).toBeGreaterThanOrEqual(map.x); expect(part.x + part.width).toBeLessThanOrEqual(map.x + map.width);
      expect(part.y + part.height).toBeLessThanOrEqual(map.y + map.height);
    }
    expect(map.x + map.width - here.x - here.width).toBeLessThanOrEqual(16);
    expect([here.width, here.height]).toEqual([48, 48]);
    await locate.click({ trial: true });
  });
}

test("목록 접기는 48px 단추다", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await setup(page);
  const toggle = listOf(page).getByRole("button", { name: "목록 접기" });
  const box = (await toggle.boundingBox())!;
  expect(box.width).toBeGreaterThanOrEqual(48); expect(box.height).toBeGreaterThanOrEqual(48);
  expect(await toggle.evaluate(node => getComputedStyle(node).borderTopWidth)).toBe("0px");
  await page.mouse.click(box.x + 2, box.y + 24);
  await expect(listOf(page).getByRole("button", { name: "목록 펼치기" })).toBeVisible();
});

for (const [width, height, place] of [[1024, 768, "over"], [1199, 800, "over"], [1200, 800, "beside"], [1440, 900, "beside"], [1920, 1080, "beside"]] as const) {
  test(`${width}px 목록은 왼쪽 400px이고 상세는 ${place === "beside" ? "목록 옆 카드" : "목록 자리"}에 열린다`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await setup(page);
    const list = (await listOf(page).boundingBox())!;
    const panel = (await page.locator(".public-fuel-top").boundingBox())!;
    expect([panel.x, Math.round(panel.width)]).toEqual([0, 400]);
    expect(list.x).toBe(0);
    expect(list.width).toBeCloseTo(400, 0);
    expect((await canvasOf(page).boundingBox())!.x).toBeCloseTo(400, 0);
    const row = rankRows(page).first();
    const plain = await row.evaluate(node => getComputedStyle(node.closest("li") ?? node).backgroundColor);
    await row.click();
    const detail = page.getByRole("complementary", { name: "선택 장소 상세" });
    await expect(detail).toBeVisible();
    const card = (await detail.boundingBox())!;
    const close = (await detail.getByRole("button", { name: "상세 닫기" }).boundingBox())!;
    expect([Math.round(close.width), Math.round(close.height)]).toEqual([48, 48]);
    expect(card.y + card.height).toBeLessThanOrEqual(height);
    if (place === "beside") {
      expect([Math.round(card.x), Math.round(card.y), Math.round(card.width)]).toEqual([416, 16, 390]);
      expect(card.height).toBeLessThanOrEqual(height - 32);
      // 목록과 칩은 그대로 보이고 고른 줄에 옅은 바탕이 생긴다.
      await row.click({ trial: true });
      await topBarOf(page).getByRole("button", { name: /^유종·필터/ }).click({ trial: true });
      expect(await row.evaluate(node => getComputedStyle(node.closest("li") ?? node).backgroundColor)).not.toBe(plain);
    } else {
      expect(card.x).toBeLessThanOrEqual(1);
      expect(card.x + card.width).toBeLessThanOrEqual(401);
    }
  });
}

test("현위치 점이 화면 안에 있으면 지도 중심 대신 현위치와 주유소를 함께 담는다", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await setup(page);
  await page.evaluate(({ longitude, latitude }) => {
    // setup이 넣은 모의 위치 객체의 동작만 바꾼다.
    Object.assign(navigator.geolocation, {
      getCurrentPosition: (done: (position: unknown) => void) => done({ coords: { longitude, latitude } }),
      watchPosition: () => 1, clearWatch: () => undefined,
    });
  }, center);
  await page.getByRole("button", { name: "내 위치 주변 유가 보기" }).click();
  await expect(page.getByRole("img", { name: "내 위치" })).toBeVisible();
  await expect.poll(() => camera(page)).toMatchObject({ moving: false, zoom: expect.closeTo(14, 6) });
  // 현위치를 왼쪽 가장자리로 밀어, 지도 중심을 담을 때와 결과가 달라지게 한다.
  await canvasOf(page).evaluate(el => (el as MapElement)._maplibreMap.panBy([150, 0], { duration: 0 }));
  await listOf(page).getByRole("button", { name: /지도 위치로 이동$/ }).first().click();
  await expect.poll(async () => {
    const [dot, map] = [(await page.getByRole("img", { name: "내 위치" }).boundingBox())!, (await canvasOf(page).boundingBox())!];
    return Math.abs(dot.x + dot.width / 2 - map.x - map.width / 2);
  }).toBeLessThan(40);
});

for (const width of [390, 1440]) {
  test(`${width}px 주유소의 상세·목록 위치 이동은 직전 위치와 주유소를 함께 보이고 확대하지 않으며 필터를 유지한다`, async ({ page }) => {
    await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
    const queries = await setup(page, "D047");
    const list = listOf(page);
    const detail = page.getByRole("complementary", { name: "선택 장소 상세" });
    const filterButton = page.getByRole("button", { name: /^유종·필터/ });
    await filterButton.click();
    const menu = page.getByRole("dialog", { name: "유종·필터" });
    await menu.getByRole("checkbox", { name: flagLabels.self_only, exact: true }).check();
    await page.keyboard.press("Escape");
    await expect(rankRows(page)).toHaveCount(2);

    const zoom = (await camera(page)).zoom + 1;
    // 휴대폰에는 확대 단추가 없다(두 손가락으로 확대한다).
    if (width >= 1024) await canvasOf(page).locator(".maplibregl-ctrl-zoom-in").click();
    else await canvasOf(page).evaluate(el => (el as MapElement)._maplibreMap.jumpTo({ zoom: (el as MapElement)._maplibreMap.getZoom() + 1 }));
    await expect.poll(() => camera(page)).toMatchObject({ moving: false, zoom: expect.closeTo(zoom, 6) });
    const initial = await camera(page);
    const position = (target: typeof center) => ({
      longitude: expect.closeTo(target.longitude, 6), latitude: expect.closeTo(target.latitude, 6),
    });
    // 두 점이 모두 지도 안이면서 맨 위 줄에 가리지 않아야 한다.
    const uncovered = (points: (typeof center)[]) => canvasOf(page).evaluate((el, points) => {
      const map = (el as MapElement)._maplibreMap, box = el.getBoundingClientRect();
      const summary = document.querySelector(".public-fuel-top")!.getBoundingClientRect();
      return !map.isMoving() && points.every(({ longitude, latitude }) => {
        const { x, y } = map.project([longitude, latitude]);
        const left = box.left + x, top = box.top + y;
        const covered = left >= summary.left && left <= summary.right && top >= summary.top && top <= summary.bottom;
        return x >= 0 && x <= box.width && y >= 0 && y <= box.height && !covered;
      });
    }, points);
    const moveTo = async (target: typeof center, click: () => Promise<void>) => {
      const before = await camera(page);
      await click();
      await expect(detail).toBeHidden();
      await expect.poll(() => uncovered([before, target])).toBe(true);
      expect((await camera(page)).zoom).toBeLessThanOrEqual(before.zoom + 1e-6);
    };
    const expectRanking = async () => {
      const now = await camera(page);
      await expect.poll(() => queries.at(-1)).toMatchObject({ ...position(now), product_code: "D047", self_only: true, offset: 0 });
    };

    // 두 순위 지점과 지도 목록의 지점을 구분해 잘못된 행·기존 선택을 중심으로 쓰는 경우도 잡는다.
    const [rowStation, detailStation] = stations.slice(-2);
    await rankRows(page).last().click();
    await expect(detail.getByRole("heading", { name: detailStation.name, exact: true })).toBeVisible();
    // 휴대폰은 아래 시트가 표식을 가리므로 배율은 두고 시트 위로 옮긴다. 넓은 화면은 표식이 보이므로 그대로다.
    await expect.poll(() => camera(page)).toMatchObject({ ...(width === 1440 && position(initial)), moving: false, zoom: expect.closeTo(zoom, 6) });
    await expect.poll(() => canvasOf(page).evaluate((el, at) => {
      const { x, y } = (el as MapElement)._maplibreMap.project([at.longitude, at.latitude]), box = el.getBoundingClientRect();
      const sheet = document.querySelector(".public-fuel-detail-layer > .kt-map-detail")!.getBoundingClientRect();
      return innerWidth < 1024 ? box.top + y < sheet.top : box.left + x > sheet.right;
    }, detailStation)).toBe(true);
    const toMap = detail.getByRole("button", { name: "지도 위치로 이동", exact: true });
    const title = (await detail.getByRole("heading", { name: detailStation.name }).boundingBox())!, icon = (await toMap.boundingBox())!;
    const panel = (await detail.boundingBox())!, circle = (await toMap.locator("svg").boundingBox())!;
    expect((await toMap.innerText()).trim()).toBe("");
    const close = (await detail.getByRole("button", { name: "상세 닫기" }).boundingBox())!;
    // 이름, 위치 이동, 닫기 순서다.
    expect(title.x - panel.x).toBeLessThanOrEqual(24);
    expect(icon.x).toBeGreaterThanOrEqual(title.x + title.width);
    expect(icon.x + icon.width).toBeLessThanOrEqual(close.x);
    expect(icon.width).toBeGreaterThanOrEqual(48);
    expect(circle.width).toBeLessThanOrEqual(icon.width);
    await moveTo(detailStation, () => toMap.click());
    await expectRanking();

    await moveTo(rowStation, () => list.getByRole("button", { name: rowStation.name + " 지도 위치로 이동", exact: true }).click());
    await expectRanking();

    // 멀리 떨어진 곳을 보다가 이동하면 둘 다 보이도록 축소한다.
    await canvasOf(page).evaluate(el => (el as MapElement)._maplibreMap.panBy([2500, 600], { duration: 0 }));
    await expect.poll(async () => (await camera(page)).moving).toBe(false);
    const far = await camera(page);
    await moveTo(rowStation, () => list.getByRole("button", { name: rowStation.name + " 지도 위치로 이동", exact: true }).click());
    expect((await camera(page)).zoom).toBeLessThan(far.zoom - .5);
    await canvasOf(page).evaluate((el, at) => (el as MapElement)._maplibreMap.jumpTo(at), { center: [rowStation.longitude, rowStation.latitude] as [number, number], zoom });
    await expect(list.getByRole("button", { name: rowStation.name + " 지도 위치로 이동", exact: true })).toBeVisible();

    // 강조 마커의 실제 화면 좌표를 눌러 아래 캔버스로 클릭이 통과하는 회귀를 잡는다.
    const marker = canvasOf(page).getByRole("button", { name: new RegExp(rowStation.name), pressed: true });
    await expect(marker).toBeVisible();
    const point = await marker.evaluate(element => {
      const box = element.getBoundingClientRect();
      const x = box.left + box.width / 2, y = box.top + box.height / 2;
      return { x, y, hitsMarker: element.contains(document.elementFromPoint(x, y)) };
    });
    expect(point.hitsMarker).toBe(true);
    await page.mouse.click(point.x, point.y);
    await expect(detail.getByRole("heading", { name: rowStation.name, exact: true })).toBeVisible();
    await detail.getByRole("button", { name: "상세 닫기" }).click();

    await sortOf(page).click();
    await expect(sortOf(page)).toHaveAttribute("aria-pressed", "false");
    await moveTo(center, () => list.getByRole("button", { name: "지도 표시 지점 지도 위치로 이동", exact: true }).click());
    await expect(sortOf(page)).toHaveAttribute("aria-pressed", "false");
    await filterButton.click();
    await expect(menu.getByRole("checkbox", { name: flagLabels.self_only, exact: true })).toBeChecked();
    await expect(menu.getByRole("checkbox", { name: "경유", exact: true })).toBeChecked();
  });

  test(`${width}px 지도 이동으로 범위·중심이 바뀌고 접기와 정렬 전환은 카메라를 유지한다`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const queries = await setup(page);
    const list = listOf(page);
    const initial = await camera(page);
    await list.getByRole("button", { name: "목록 접기" }).click();
    await sortOf(page).click();
    await expect(sortOf(page)).toHaveAttribute("aria-pressed", "false");
    await expect(list.getByRole("button", { name: "목록 펼치기" })).toHaveAttribute("aria-expanded", "false");
    await list.getByRole("button", { name: "목록 펼치기" }).click();
    await expect(list.getByRole("button", { name: "지도 표시 지점 서울 용산구", exact: true })).toBeVisible();
    await expect(rankRows(page)).toHaveCount(0);
    await list.getByRole("button", { name: "목록 접기" }).click();
    await sortOf(page).click();
    await expect(list.getByRole("button", { name: "목록 펼치기" })).toHaveAttribute("aria-expanded", "false");
    await list.getByRole("button", { name: "목록 펼치기" }).click();
    await expect(rankRows(page)).toHaveCount(100);
    expect(await camera(page)).toMatchObject({ latitude: initial.latitude, longitude: initial.longitude, zoom: initial.zoom });
    await moveMap(page, 6000);
    await expect(rankRows(page)).toHaveCount(13);
    const moved = await camera(page);
    const latest = queries.at(-1)!;
    expect(latest).toMatchObject({ search_area: "viewport", offset: 0 });
    expect(latest.longitude).toBeCloseTo(moved.longitude, 7);
    expect(latest.latitude).toBeCloseTo(moved.latitude, 7);
    for (const key of ["west", "south", "east", "north"] as const) {
      expect(latest.bounds?.[key]).toBeCloseTo(moved.bounds[key], 7);
    }
    await expect(list).toContainText("13곳");
    await expect(rankRows(page).first()).toContainText(stations.at(-13)!.name);
    // 모서리는 5km 밖이어도 모든 변의 중점이 5km 안이면 반경으로 돌아가야 한다.
    expect(await moveMap(page, 4950)).toBeGreaterThan(5000);
    await expect(rankRows(page)).toHaveCount(100);
    expect(queries.at(-1)).toMatchObject({ search_area: "radius_5km", offset: 0 });
    expect(queries.at(-1)).not.toHaveProperty("bounds");
    await expect(canvasOf(page)).toHaveCount(1);
    await expect(page.locator("html")).not.toHaveAttribute("data-location-requested", "true");
  });
}

test("지도 유종·조건을 그대로 순위 요청에 보내고 새 필터는 첫 페이지에서 시작한다", async ({ page }) => {
  const queries = await setup(page);
  const before = queries.at(-1)!;
  for (const key of [...Object.keys(flagLabels), "brands", "near_min", "bounds"]) expect(before).not.toHaveProperty(key);
  await listOf(page).getByRole("button", { name: /더 보기/ }).press("Enter");
  await expect(rankRows(page)).toHaveCount(200);
  await page.getByRole("button", { name: /^유종·필터/ }).click();
  const menu = page.getByRole("dialog", { name: "유종·필터" });
  for (const label of Object.values(flagLabels)) await menu.getByRole("checkbox", { name: label, exact: true }).check();
  await menu.getByRole("combobox", { name: /지도 최저가/ }).selectOption("70");
  await menu.getByRole("checkbox", { name: /알뜰주유소/ }).uncheck();
  const flags = Object.fromEntries(Object.keys(flagLabels).map(key => [key, true]));
  await expect.poll(() => queries.at(-1)).toMatchObject({ ...flags, product_code: "B027", offset: 0, near_min: 70,
    brands: ["SKE", "GSC", "HDO", "SOL", "NHO", "RTX", "NCO", "ETC"] });
  await menu.getByRole("checkbox", { name: "경유", exact: true }).check();
  await expect.poll(() => queries.at(-1)).not.toHaveProperty("near_min");
  await page.keyboard.press("Escape");
  const product = listOf(page).getByRole("combobox", { name: "정렬 기준 유종" });
  await expect(product.locator("option")).toHaveText(["휘발유", "경유"]);
  await product.selectOption("D047");
  await expect.poll(() => queries.at(-1)).toMatchObject({ ...flags, product_code: "D047", offset: 0 });
  expect(queries.at(-1)).not.toHaveProperty("near_min");
  await expect(rankRows(page)).toHaveCount(2);
  await expect(rankRows(page).first()).toContainText(stations.at(-2)!.name);
});

for (const product of ["D047", "B034", "C004", "K015"]) {
  test(`기존 유종 링크 ${product}로 열면 해당 유종의 순위를 요청한다`, async ({ page }) => {
    const queries = await setup(page, product);
    expect(queries.at(-1)).toMatchObject({ product_code: product, search_area: "radius_5km", offset: 0 });
  });
}

test("목록 옆에 상세를 두고 보는 동안 순위와 스크롤이 그대로이고, 지도를 직접 움직이면 새로 고친다", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const queries = await setup(page);
  const row = rankRows(page).nth(20);
  await row.scrollIntoViewIfNeeded();
  const scroll = listOf(page).locator(".fuel-station-scroll");
  const top = await scroll.evaluate(node => node.scrollTop);
  expect(top).toBeGreaterThan(0);
  const asked = queries.length;
  const detail = page.getByRole("complementary", { name: "선택 장소 상세" });
  // 같은 줄을 거듭 눌러도 상세는 하나다.
  for (let i = 0; i < 3; i++) await row.click();
  await expect(detail).toHaveCount(1);
  await page.waitForTimeout(1_000);
  expect(queries).toHaveLength(asked);
  expect(await scroll.evaluate(node => node.scrollTop)).toBe(top);
  // 뒤로 가기 한 번으로 닫히고, 지도를 움직이기 전에는 닫은 뒤에도 순위가 그대로다.
  await page.goBack();
  await expect(detail).toHaveCount(0);
  await expect(row).toBeFocused();
  await page.waitForTimeout(600);
  expect(queries).toHaveLength(asked);

  await row.click();
  await expect(detail).toHaveCount(1);
  await page.mouse.move(1200, 450); await page.mouse.down(); await page.mouse.move(1100, 420, { steps: 5 }); await page.mouse.up();
  await expect.poll(() => queries.length).toBeGreaterThan(asked);
  await expect(detail).toHaveCount(1);
});

test("상세 카드를 연 채 확대해도 보이는 지도의 가운데가 그대로이고, 카드에 가린 표식에 초점이 가면 드러난다", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await setup(page);
  await rankRows(page).first().click();
  const detail = page.getByRole("complementary", { name: "선택 장소 상세" });
  await expect(detail).toBeVisible();
  await page.waitForTimeout(400);
  await expect.poll(async () => (await camera(page)).moving).toBe(false);
  const middle = () => canvasOf(page).evaluate(el => {
    const map = (el as MapElement)._maplibreMap;
    return map.unproject([(406 + el.clientWidth) / 2, el.clientHeight / 2]).toArray();
  });
  const before = await middle(), zoom = (await camera(page)).zoom;
  await canvasOf(page).locator(".maplibregl-ctrl-zoom-in").click();
  await expect.poll(() => camera(page)).toMatchObject({ moving: false, zoom: expect.closeTo(zoom + 1, 5) });
  const after = await middle();
  expect(after[0]).toBeCloseTo(before[0], 5); expect(after[1]).toBeCloseTo(before[1], 5);

  const marker = page.getByRole("button", { name: /지도 표시 지점/ });
  await expect(marker).toBeVisible();
  await canvasOf(page).evaluate((el, at) => {
    const map = (el as MapElement)._maplibreMap;
    const point = map.project([at.longitude, at.latitude]);
    map.panBy([point.x - 200, point.y - 200], { animate: false });
  }, center);
  await page.waitForTimeout(600);
  await page.keyboard.press("Shift");
  await marker.focus();
  const card = (await detail.boundingBox())!;
  await expect.poll(async () => (await marker.boundingBox())!.x).toBeGreaterThanOrEqual(card.x + card.width);
  await expect(marker).toBeFocused();
});

test("눕힌 휴대폰(667x375)은 왼쪽 칸이 화면의 절반을 넘지 않고 확대 단추가 없다", async ({ page }) => {
  await page.setViewportSize({ width: 667, height: 375 });
  await setup(page);
  expect((await listOf(page).boundingBox())!.width).toBeLessThanOrEqual(334);
  await expect(canvasOf(page).locator(".maplibregl-ctrl-zoom-in")).toBeHidden();
});
