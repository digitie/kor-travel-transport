import { expect, test } from "@playwright/test";
import { isolatePublicFuel } from "./public-fuel-isolation";

test.skip(process.env.E2E_PUBLIC_FUEL !== "true", "공개 유가 전용 시나리오");

test.use({ permissions: ["geolocation"], geolocation: { latitude: 37.55, longitude: 126.98 } });

for (const width of [320, 390, 1440]) {
  test(`주변 최저가에서 목적지를 공유하고 원래 지도로 복귀한다 (${width}px)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await isolatePublicFuel(page);
    await page.addInitScript(() => Object.defineProperty(navigator, "share", {
      value: async (data: ShareData) => { document.body.dataset.sharedAddress = data.text; },
    }));
    await page.route("**/api/public/fuel/places?*", route => route.fulfill({
      json: { items: [], total: 0, clustered: false, fuel_statistics: [], available_sources: [] },
    }));
    await page.route("**/api/public/fuel/nearby", route => {
      expect(route.request().method()).toBe("POST");
      expect(new URL(route.request().url()).search).toBe("");
      const q = route.request().postDataJSON();
      expect(q.longitude).toBe(126.98);
      expect(q.latitude).toBe(37.55);
      const product = q.product_code;
      return route.fulfill({ json: { collection: { status: "ready", stale: false }, products: [{
        product_code: product, ranked_stations: product === "D047" ? [] : [
          { station_key: "42", name: "한강주유소", address: "서울 용산구 한강대로 42", latitude: 37.547, longitude: 126.977, price: 1590, distance_m: 432 },
        ],
      }] } });
    });
    await page.goto("/");
    const trigger = page.getByRole("button", { name: "주변 최저가" });
    await trigger.click();
    const marker = page.getByRole("button", { name: "1위 한강주유소, 1,590원", exact: true });
    await marker.click();
    await page.getByRole("button", { name: "주소 공유", exact: true }).click();
    await expect(page.locator("body")).toHaveAttribute("data-shared-address", "서울 용산구 한강대로 42");
    await page.getByText("길찾기", { exact: true }).click();
    await expect(page.getByRole("link", { name: "카카오맵" })).toHaveAttribute("href", /37\.547,126\.977/);
    await page.getByLabel("비교할 유종").selectOption("D047");
    await expect(page.getByText(/가격이 등록된 주유소가 없습니다/)).toBeVisible();
    await expect(marker).toHaveCount(0);
    await page.getByRole("button", { name: "일반 지도로" }).click();
    await expect(trigger).toBeFocused();
    await trigger.click();
    await page.goBack();
    await expect(trigger).toBeVisible();
  });
}

test("위치를 거부하면 가격 요청 없이 일반 지도로 돌아간다", async ({ page }) => {
  await isolatePublicFuel(page);
  await page.addInitScript(() => Object.defineProperty(navigator, "geolocation", {
    value: { getCurrentPosition: (_ok: unknown, fail: (e: { code: number }) => void) => fail({ code: 1 }) },
  }));
  let requests = 0;
  page.on("request", request => { if (new URL(request.url()).pathname === "/api/public/fuel/nearby") requests++; });
  await page.goto("/");
  await page.getByRole("button", { name: "주변 최저가" }).click();
  await expect(page.getByText(/위치 권한이 거부되었습니다/)).toBeVisible();
  await page.getByRole("button", { name: "일반 지도로" }).click();
  await expect(page.getByRole("button", { name: "주변 최저가" })).toBeVisible();
  expect(requests).toBe(0);
});

test("검색을 닫은 뒤 늦게 온 위치 오류가 GPS 재요청을 일으키지 않는다", async ({ page }) => {
  await isolatePublicFuel(page);
  await page.addInitScript(() => {
    let calls = 0;
    Object.defineProperty(navigator, "geolocation", { value: {
      getCurrentPosition(_ok: unknown, fail: (error: { code: number }) => void) {
        document.body.dataset.gpsCalls = String(++calls);
        window.addEventListener("test-location-failed", () => fail({ code: 2 }), { once: true });
      },
    } });
  });
  await page.goto("/");
  const trigger = page.getByRole("button", { name: "주변 최저가" });
  await trigger.click();
  await expect(page.locator("body")).toHaveAttribute("data-gps-calls", "1");
  await page.keyboard.press("Escape");
  await expect(trigger).toBeFocused();
  await page.evaluate(() => window.dispatchEvent(new Event("test-location-failed")));
  await expect(page.locator("body")).toHaveAttribute("data-gps-calls", "1");
});
