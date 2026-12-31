import type { Page, Locator } from "@playwright/test";
import { FUEL_PRODUCT_LABELS } from "../lib/transport-presentation";
import { MAP_FALLBACK_IMAGE } from "../lib/map-fallback";

const TILE = Buffer.from(MAP_FALLBACK_IMAGE.split(",")[1], "base64");

/**
 * 공개 유가 격리 e2e의 외부 요청 차단. 외부 호스트는 막되 VWorld 배경지도 타일(WMTS)만 1px 성공 이미지로 채운다.
 *
 * 타일까지 막으면 VWorld 키로 빌드한 서버에서는 지도 첫 idle 뒤(시험 단계와 무관한 시각) "지도 타일 오류" 알림이 범위 요약 위 줄
 * (`.map-feedback`, 34.5px)에 생겨 요약 전체가 내려간다. 요약 위치를 전후로 재거나 같은 줄의 두 요소를 차례로 재는 검사가 그 순간에
 * 걸리면 34.5px 어긋남으로 실패했다(FUEL-PUBLIC-MAP-RETRY-E2E, 부하 중 public-fuel-ui2 "가격 아이콘 하나"). 키 없이 빌드하면
 * "지도 키 없음" 알림이 처음부터 있어 이 차이가 숨는다 — 빌드 키에 따라 결과가 갈리지 않게 타일은 늘 성공시킨다.
 */
export async function isolatePublicFuel(page: Page) {
  await page.route("**/map-auth/fuel/session", route => route.fulfill({ json: { authenticated: true, remember_me: true } }));
  // 지역 경계도 인증된 세션의 응답으로 모의한다. 실제 BFF의 401은 세션 만료를 뜻한다.
  await page.route("**/api/public/fuel/region-boundary?*", route => route.fulfill({ json: { boundary: null } }));
  await page.route((url) => /^https?:$/.test(url.protocol) && !["127.0.0.1", "localhost"].includes(url.hostname), (route) => route.abort());
  // 나중에 등록한 route가 먼저 처리된다.
  await page.route("https://api.vworld.kr/req/wmts/**", (route) => route.fulfill({
    contentType: "image/png", headers: { "access-control-allow-origin": "*" }, body: TILE,
  }));
  await page.route("**/api/public/fuel/nearby", route => {
    const { search_area, product_code } = route.request().postDataJSON();
    return route.fulfill({ json: {
      search_area, collection: { status: "ready", stale: false },
      products: [{ product_code, product_name: FUEL_PRODUCT_LABELS[product_code], station_count: 0, ranked_stations: [] }],
    } });
  });
}

/** 맨 위 줄: 지역 이동, 로그아웃, 유종·필터와 칩(휴대폰은 지도 위, 넓은 화면은 왼쪽 칸). */
export const topBarOf = (page: Page) => page.locator(".public-fuel-top");
/** 지금 보는 지역의 이름. 주유소 수를 알면 "서울 중구 4곳"처럼 붙는다. */
export const regionNameOf = (page: Page) => topBarOf(page).locator(".public-fuel-region-name");
/** 유종 칸. 묶음의 이름이 어느 지역의 통계인지 알린다. */
export const regionStatsOf = (page: Page) => page.getByRole("region", { name: "현재 지도 범위 유가 통계" }).getByRole("group", { name: /지역 가격 통계$/ });
/** 단추의 누르는 높이. 칩은 36px로 보이고 ::after가 위아래로 넓힌다. */
export const tapHeight = (control: Locator) => control.evaluate(node => {
  const box = node.getBoundingClientRect(), x = box.x + box.width / 2;
  const hit = (y: number) => node.contains(document.elementFromPoint(x, y));
  let top = box.y + 1, bottom = box.bottom - 1;
  while (hit(top - 1)) top--;
  while (hit(bottom + 1)) bottom++;
  return Math.round(bottom - top + 1);
});
