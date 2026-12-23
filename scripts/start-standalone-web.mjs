// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Youn-sok Choi (digitie)
// `next build` 결과를 배포 이미지와 같은 파일로 띄운다(Dockerfile의 runner 단계와 같은 배치). 웹 앱 폴더에서 실행한다.
// 사용: node <저장소>/scripts/start-standalone-web.mjs [--hostname 127.0.0.1] [--port 3000]
import { cpSync, existsSync } from "node:fs";
import { pathToFileURL } from "node:url";
import path from "node:path";
import { parseArgs } from "node:util";

const { values } = parseArgs({ options: { hostname: { type: "string", default: "127.0.0.1" }, port: { type: "string", default: "3000" } } });
const app = path.resolve(".next/standalone");
if (existsSync("public")) cpSync("public", path.join(app, "public"), { recursive: true });
cpSync(".next/static", path.join(app, ".next/static"), { recursive: true });
process.env.HOSTNAME = values.hostname;
process.env.PORT = values.port;
await import(pathToFileURL(path.join(app, "server.js")).href);
