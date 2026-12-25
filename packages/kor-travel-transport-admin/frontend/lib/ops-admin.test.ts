import { expect, test } from "vitest";

import { adminHeaders, opsAdminHeaders } from "./ops-admin";

test("관리 헤더를 새 이름과 옛 이름으로 같은 값으로 보낸다", () => {
  const admin = { actor: "관리자", roles: ["admin", "operator"] } as Parameters<typeof adminHeaders>[0];
  for (const headers of [new Headers(adminHeaders(admin, "t".repeat(32))), opsAdminHeaders(admin, "t".repeat(32))]) {
    const pairs = [["admin-proxy-secret", "admin-token"], ["actor", "admin-actor"], ["roles", "admin-roles"]];
    if (headers.has("x-transport-admin-actor-name")) pairs.push(["actor-name", "admin-actor-name"]);
    for (const [next, old] of pairs) {
      expect(headers.get("x-kor-travel-transport-" + next)).toBeTruthy();
      expect(headers.get("x-kor-travel-transport-" + next)).toBe(headers.get("x-transport-" + old));
    }
  }
  expect(opsAdminHeaders(admin, "t").has("x-kor-travel-transport-actor-name")).toBe(true);
});
