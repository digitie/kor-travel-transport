// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Youn-sok Choi (digitie)
"use strict";

// 새 이미지 안에서 USER node로 실행한다. 서버·로그인·외부 요청은 시작하지 않는다.
// 개발 도구와 다른 CPU의 파일은 공용 `@kor-travel/ui/check-web-image.cjs`(ui 1.9.0부터 있다)가 본다. 여기서는 그 밖의 것을 본다.
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

const RELEASE_ENV = { frontend: "RELEASE_SHA", "transport-admin-web": "TRANSPORT_ADMIN_RELEASE_SHA" };

function check(condition, code) {
  if (!condition) throw Object.assign(new Error(code), { code });
}

function file(root, relative) {
  const result = path.resolve(root, relative);
  check(result.startsWith(path.resolve(root) + path.sep), "RUNTIME_PATH");
  fs.accessSync(result, fs.constants.R_OK);
  return result;
}

const json = (root, relative) => JSON.parse(fs.readFileSync(file(root, relative), "utf8"));

async function inspectFiles(root, role) {
  check(role in RELEASE_ENV, "RUNTIME_ROLE");
  file(root, "server.js");
  const routes = Object.values(json(root, ".next/server/app-paths-manifest.json"));
  check(routes.length > 0, "RUNTIME_ROUTES");
  for (const entry of routes) file(path.join(root, ".next/server"), entry);
  // standalone은 정적 파일을 담지 않아 Dockerfile이 따로 복사한다. 빠지면 화면이 스타일과 스크립트 없이 뜬다.
  const assets = fs.readdirSync(path.join(root, ".next/static"), { recursive: true });
  for (const type of [".js", ".css"]) check(assets.some((name) => name.endsWith(type)), "RUNTIME_STATIC");
  if (role === "frontend") {
    // 30일 전체 이력은 next.config rewrite → pages API가 맡는다. 산출물이 빠지면 공개 전체 이력이 404가 된다.
    const entry = json(root, ".next/server/pages-manifest.json")["/api/full-history"];
    check(typeof entry === "string", "RUNTIME_FULL_HISTORY_ROUTE");
    file(path.join(root, ".next/server"), entry);
  } else {
    for (const name of ["maplibre-gl-worker.mjs", "maplibre-gl-shared.mjs"]) file(root, "public/maplibre/" + name);
    // Manager가 이미지 안에서 직접 부르는 비밀번호 모듈. 앱 코드가 묶어 넣어 추적에서 빠질 수 있다(next.config outputFileTracingIncludes).
    const ui = path.join(root, "node_modules/@kor-travel/ui");
    for (const [name, exported] of [["admin-password", "verifyAdminPassword"], ["admin-password-rotation", "createPasswordRotation"]]) {
      const entry = json(ui, "package.json").exports?.["./" + name]?.import;
      check(typeof entry === "string", "RUNTIME_PASSWORD_MODULE");
      const loaded = await import(pathToFileURL(file(ui, entry)).href);
      check(typeof loaded[exported] === "function", "RUNTIME_PASSWORD_MODULE");
    }
  }
  // Next가 실행 중에 쓰는 캐시. 이미지의 .next는 node 소유다.
  fs.accessSync(path.join(root, ".next"), fs.constants.W_OK);
  return { compiledRoutes: routes.length };
}

function verifyIdentity(identity, env, expectedRevision, role) {
  check(role in RELEASE_ENV, "RUNTIME_ROLE");
  check(/^[a-f0-9]{40}$/.test(expectedRevision), "RUNTIME_REVISION");
  check(identity.uid === 1000 && identity.gid === 1000, "RUNTIME_USER");
  check(env.NODE_ENV === "production", "RUNTIME_NODE_ENV");
  // Docker는 HOSTNAME에 컨테이너 ID를 넣는다. 이미지가 정하지 않으면 loopback 점검이 닿지 않는다.
  check(env.HOSTNAME === "0.0.0.0" && /^[0-9]+$/.test(env.PORT ?? ""), "RUNTIME_LISTEN");
  check(env[RELEASE_ENV[role]] === expectedRevision, "RUNTIME_RELEASE");
}

async function main(argv) {
  check(argv.length === 2, "RUNTIME_ARGUMENTS");
  const [role, expectedRevision] = argv;
  const identity = { uid: process.getuid(), gid: process.getgid(), node: process.versions.node };
  verifyIdentity(identity, process.env, expectedRevision, role);
  console.log(JSON.stringify({ status: "PASS", scope: "image-files-only", role, ...identity, ...(await inspectFiles("/app", role)) }));
}

module.exports = { inspectFiles, verifyIdentity };
if (require.main === module) {
  main(process.argv.slice(2)).catch((error) => {
    // 오류 원문에는 설정값이 들어갈 수 있으므로 고정 코드만 남긴다.
    const code = typeof error.code === "string" && /^RUNTIME_[A-Z_]+$/.test(error.code) ? error.code : "RUNTIME_PROBE_FAILED";
    console.error(JSON.stringify({ status: "FAIL", code }));
    process.exitCode = 1;
  });
}
