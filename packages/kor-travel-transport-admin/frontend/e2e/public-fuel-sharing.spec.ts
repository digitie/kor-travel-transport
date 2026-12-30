// SPDX-License-Identifier: GPL-3.0-or-later
import { expect, test, type Page } from "@playwright/test";
import { isolatePublicFuel } from "./public-fuel-isolation";

test.skip(process.env.E2E_PUBLIC_FUEL !== "true", "공개 유가 전용 시나리오");
test.beforeEach(async ({ page }) => { await isolatePublicFuel(page); });

const places = "**/api/public/fuel/places?**";
const point = { latitude: 37.52, longitude: 127.04 };
const station = {
  id: 128, kind: "fuel_station", source: "opinet_browser", name: "한강검증주유소",
  address: "서울시 시험로 10", ...point, updated_at: "2026-12-29T02:00:00Z",
  prices: [{ product_code: "D047", price: 1543, observed_at: "2026-12-29T01:00:00Z" }],
};
const path = (latitude: number, longitude: number) =>
  `/?station=128&latitude=${latitude}&longitude=${longitude}&product=D047`;
const link = (page: Page) => page.getByRole("textbox", { name: "주유소 상세 링크" });

test("공개 범위의 두 끝에서 저장된 지점만 공유하고 다시 열어도 유종과 좌표를 보존한다", async ({ page }) => {
  const requests: URLSearchParams[] = [];
  await page.route(places, route => {
    const params = new URL(route.request().url()).searchParams;
    requests.push(params);
    const lower = Number(params.get("min_lat")) < 32;
    const coords = lower ? { latitude: 32, longitude: 124 } : { latitude: 39.5, longitude: 132 };
    return route.fulfill({ json: { items: [{ ...station, ...coords }] } });
  });

  for (const [lat, lon] of [[32, 124], [39.5, 132]] as const) {
    await page.goto(path(lat, lon) + "&name=가짜지점&price=9999&radius=3000");
    await expect(page.getByText(station.name, { exact: true })).toBeVisible();
    await expect(page.getByText("1,543원/L", { exact: true })).toBeVisible();
    await expect(page.getByRole("main")).not.toContainText("가짜지점");
    const params = requests[requests.length - 1];
    expect(params.get("cluster")).toBe("false");
    expect(params.get("source")).toBe("opinet_browser");
    for (const [key, value] of [["lat", lat], ["lon", lon]] as const) {
      expect(Number(params.get("min_" + key))).toBeCloseTo(value - 0.001, 6);
      expect(Number(params.get("max_" + key))).toBeCloseTo(value + 0.001, 6);
    }
    const url = new URL(await link(page).inputValue());
    expect(url.origin).toBe("https://fuel.digitie.mywire.org");
    expect([...url.searchParams.entries()].sort()).toEqual([
      ["latitude", String(lat)], ["longitude", String(lon)], ["product", "D047"], ["station", "128"],
    ]);
    // 공유 주소는 로컬 서버에서만 다시 연다.
    // 새 문서가 같은 위치를 다시 조회한 뒤 입력값을 검사한다. 서버의 로딩 화면만으로 통과하지 않는다.
    const [reloaded] = await Promise.all([
      page.waitForResponse(places, { timeout: 15_000 }),
      page.goto(url.pathname + url.search),
    ]);
    expect(reloaded.status()).toBe(200);
    expect(new URL(reloaded.url()).searchParams.toString()).toBe(params.toString());
    await expect(link(page)).toHaveValue(url.href);
    const map = page.getByRole("link", { name: "유가 지도" });
    await expect(map).toHaveAttribute("href", `/?latitude=${lat}&longitude=${lon}&product=D047`);
  }
});

test("범위를 벗어난 위도·경도와 안전하지 않은 지점 번호는 조회하지 않고 정상 링크로 복귀한다", async ({ page }) => {
  const requests: string[] = [];
  await page.route(places, route => {
    requests.push(route.request().url());
    return route.fulfill({ json: { items: [station] } });
  });
  const valid = path(point.latitude, point.longitude);
  for (const bad of [
    path(31.99999, 127), path(39.50001, 127), path(37, 123.99999), path(37, 132.00001),
    valid.replace("station=128", "station=0128"), valid.replace("station=128", "station=9007199254740992"),
  ]) {
    await page.goto(bad);
    await expect(page.getByText("주유소 공유 링크가 올바르지 않습니다.")).toBeVisible();
    await expect(link(page)).toHaveCount(0);
    await expect(page.getByRole("link", { name: "유가 지도" })).toHaveAttribute("href", "/");
  }
  expect(requests).toEqual([]);
  await page.goto(valid);
  await expect(link(page)).toBeVisible();
  expect(requests).toHaveLength(1);
});

test("모바일에서 오류와 잘못된 응답을 연속으로 거절한 뒤 다시 조회하고 복사 거부에서 회복한다", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await page.addInitScript(() => {
    let denied = true;
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: {
      async writeText(text: string) {
        if (denied) { denied = false; throw new DOMException("거부", "NotAllowedError"); }
        document.documentElement.dataset.copied = text;
      },
    } });
  });
  const responses = [
    { status: 503, json: { detail: "internal-fixture-error" } },
    { json: { items: [{ ...station, id: 129 }] } },
    { json: { items: [{ ...station, latitude: 37.54 }] } },
    { json: { items: [station, station] } },
  ];
  let calls = 0;
  await page.route(places, route => route.fulfill(responses[calls++] ?? {
    json: { items: [station], fuel_prices_stale: true },
  }));
  await page.goto(path(point.latitude, point.longitude));
  const retry = page.getByRole("button", { name: "다시 조회", exact: true });
  for (let attempt = 1; attempt <= responses.length; attempt++) {
    await expect.poll(() => calls).toBe(attempt);
    await expect(retry).toBeVisible();
    await expect(link(page)).toHaveCount(0);
    await expect(page.getByRole("main")).not.toContainText(/internal-fixture-error|한강검증주유소/);
    await retry.click();
  }
  await expect(page.getByText(/가격 정보 갱신이 지연/)).toBeVisible();
  await expect(retry).toHaveCount(0);
  expect(calls).toBe(responses.length + 1);
  const copy = page.getByRole("button", { name: "링크 복사", exact: true });
  await copy.click();
  await expect(link(page)).toBeFocused();
  await expect(page.getByText(/공유 링크를 길게 누르거나/)).toBeVisible();
  expect(await link(page).evaluate((input: HTMLInputElement) =>
    input.selectionStart === 0 && input.selectionEnd === input.value.length && input.readOnly)).toBe(true);
  await copy.click();
  await expect(page.getByText("주유소 상세 공유 링크를 복사했습니다.")).toBeVisible();
  await expect(page.locator("html")).toHaveAttribute("data-copied", await link(page).inputValue());
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
