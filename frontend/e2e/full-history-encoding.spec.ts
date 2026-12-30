import { expect, test } from "@playwright/test";

// 화면의 /history는 집계 시계열만 사용한다. 기존 스트림 압축 처리는 단위시험에서
// 검증하고, 공개 웹에서는 rewrite 및 Pages API 직접 호출 모두 차단하는지 확인한다.
for (const path of ["/api/backend/v1/parking/history", "/api/full-history"]) {
  test(`원본 이력은 압축과 무관하게 공개하지 않는다 ${path}`, async ({ request }) => {
    for (const encoding of ["gzip", "br, gzip", "identity"]) {
      const response = await request.get(path + "?days=30", {
        headers: { "accept-encoding": encoding }, maxRedirects: 0,
      });
      expect(response.status()).toBe(404);
      expect(response.headers()["x-transport-read-proof"]).toBeUndefined();
      expect((await response.body()).length).toBeLessThan(4096);
    }
    expect((await request.head(path)).status()).toBe(404);
  });
}
