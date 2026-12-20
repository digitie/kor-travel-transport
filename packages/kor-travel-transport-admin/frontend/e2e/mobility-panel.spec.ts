import { expect, test, type Locator } from "@playwright/test";
import { ADMIN_IDENTITY } from "./admin-identity-route";
import { openIsolatedMenuPage, requireLoopbackOrigin } from "./mobile-navigation-fixture";

const panels = [
  ["/parking-lots", "parking", "전국 주차시설"],
  ["/parking-lots", "parking-live", "연계 주차장 잔여면"],
  ["/highways", "shelters", "졸음쉼터"],
  ["/fuel", "ev", "전기차 충전소"],
  ["/ferry", "ferry", "여객선 운항 현황"],
  ["/ferry", "forecast", "운항 예보"],
  ["/ferry", "specs", "여객선 제원"],
] as const;

// 문서 폭이 정상이어도 카드 안쪽 격자와 검색 버튼이 넘칠 수 있다.
async function expectFit(card: Locator) {
  await expect.poll(() => card.evaluate(root => {
    const box = root.getBoundingClientRect();
    const nodes = [root, ...root.querySelectorAll<HTMLElement>("[aria-busy], [aria-busy] > *, article p, button, input")];
    return nodes.filter(node => {
      const rect = node.getBoundingClientRect();
      return rect.width === 0 || rect.left < box.left - 1 || rect.right > box.right + 1 ||
        rect.left < -1 || rect.right > window.innerWidth + 1 ||
        (node.tagName !== "INPUT" && node.scrollWidth > node.clientWidth + 1);
    }).map(node => [node.tagName, node.clientWidth, node.scrollWidth]);
  })).toEqual([]);
}

for (const [path, dataset, title] of panels) {
  test(`${title} 긴 이름과 주소, 검색과 페이지 이동이 카드 안에 남는다`, async ({ page, baseURL }) => {
    const origin = requireLoopbackOrigin(baseURL);
    await page.route(url => url.origin !== origin, route => route.abort());
    await page.route("**/api/admin/me", route => route.fulfill({ json: ADMIN_IDENTITY }));
    await page.setViewportSize({ width: 390, height: 844 });
    await openIsolatedMenuPage(page, baseURL, path);
    const name = "제주여객터미널".repeat(8) + "LongName".repeat(12);
    const address = "SeoulRoad".repeat(12) + "서울특별시".repeat(10);
    const collected_at = new Date().toISOString();
    await page.route(url => url.origin === origin && url.pathname === `/api/transport/transport/mobility/${dataset}`, route => {
      const params = new URL(route.request().url()).searchParams;
      if (params.get("q")) return route.fulfill({ status: 422, json: { detail: "조회 오류 " + address } });
      const next = params.get("offset") === "5";
      const label = (next ? "후속" : "처음") + name;
      return route.fulfill({ json: {
        collected_at, has_more: !next,
        items: [{
          ...(path === "/ferry" ? { vessel_name: label } : { name: label }),
          address, road_address: address, operating_route_name: address,
          control_reason_name: address, vessel_type_name: address, departure_time: "710",
        }],
      } });
    });
    const summary = page.locator("summary").filter({ hasText: new RegExp(`^${title}$`) });
    const card = page.locator("details").filter({ has: summary });
    await summary.click();
    const article = card.getByRole("article");
    await expect(article).toContainText("처음" + name);
    await expect(article).toContainText(address);
    for (const width of [390, 320, 375, 1440]) {
      await page.setViewportSize({ width, height: 844 });
      await expectFit(card);
    }
    await page.setViewportSize({ width: 320, height: 844 });
    await card.getByRole("button", { name: "다음" }).click();
    await expect(article).toContainText("후속" + name);
    await expectFit(card);
    await card.getByRole("textbox").fill(name.slice(0, 100));
    await card.getByRole("button", { name: "검색" }).click();
    await expect(card.getByRole("status")).toHaveText("조회 오류 " + address);
    await expectFit(card);
  });
}
