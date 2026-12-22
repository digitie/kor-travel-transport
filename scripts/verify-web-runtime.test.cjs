// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Youn-sok Choi (digitie)
"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { inspectFiles, verifyIdentity } = require("./verify-web-runtime.cjs");

function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "transport-runtime-contract-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const entries = {
    "server.js": "",
    ".next/server/app-paths-manifest.json": JSON.stringify({ "/page": "app/page.js" }),
    ".next/server/app/page.js": "",
    ".next/server/pages-manifest.json": JSON.stringify({ "/api/full-history": "pages/api/full-history.js" }),
    ".next/server/pages/api/full-history.js": "",
    "public/maplibre/maplibre-gl-worker.mjs": "",
    "public/maplibre/maplibre-gl-shared.mjs": "",
  };
  for (const [name, content] of Object.entries(entries)) {
    fs.mkdirSync(path.dirname(path.join(root, name)), { recursive: true });
    fs.writeFileSync(path.join(root, name), content);
  }
  return root;
}

for (const role of ["frontend", "transport-admin-web"]) {
  test("정상 산출물 허용: " + role, (t) => assert.deepEqual(inspectFiles(fixture(t), role), { compiledRoutes: 1 }));
}
for (const [role, missing] of [
  ["transport-admin-web", "server.js"],
  ["transport-admin-web", "public/maplibre/maplibre-gl-shared.mjs"],
  ["transport-admin-web", ".next/server/app/page.js"],
  ["frontend", ".next/server/pages/api/full-history.js"],
]) {
  test("누락된 실행 파일 거절: " + missing, (t) => {
    const root = fixture(t);
    fs.unlinkSync(path.join(root, missing));
    assert.throws(() => inspectFiles(root, role), { code: "ENOENT" });
  });
}
test("공개 웹은 전체 이력 pages API가 있어야 한다", (t) => {
  const root = fixture(t);
  fs.writeFileSync(path.join(root, ".next/server/pages-manifest.json"), "{}");
  assert.throws(() => inspectFiles(root, "frontend"), { code: "RUNTIME_FULL_HISTORY_ROUTE" });
});
test("산출물 폴더 밖을 가리키는 route는 거절", (t) => {
  const root = fixture(t);
  fs.writeFileSync(path.join(root, ".next/server/app-paths-manifest.json"), JSON.stringify({ "/page": "../../server.js" }));
  assert.throws(() => inspectFiles(root, "frontend"), { code: "RUNTIME_PATH" });
});

const sha = "a".repeat(40);
const env = { NODE_ENV: "production", HOSTNAME: "0.0.0.0", PORT: "12305", TRANSPORT_ADMIN_RELEASE_SHA: sha };
const node = { uid: 1000, gid: 1000 };
test("정상 실행 조건 허용", () => verifyIdentity(node, env, sha, "transport-admin-web"));
for (const [name, identity, override] of [
  ["root", { uid: 0, gid: 0 }, {}],
  ["다른 revision", node, { TRANSPORT_ADMIN_RELEASE_SHA: "b".repeat(40) }],
  ["컨테이너 ID가 들어간 HOSTNAME", node, { HOSTNAME: "0f1e2d3c4b5a" }],
  ["포트 없음", node, { PORT: undefined }],
  ["개발 모드", node, { NODE_ENV: "development" }],
]) {
  test("잘못된 실행 조건 거절: " + name, () => {
    assert.throws(() => verifyIdentity(identity, { ...env, ...override }, sha, "transport-admin-web"));
  });
}
