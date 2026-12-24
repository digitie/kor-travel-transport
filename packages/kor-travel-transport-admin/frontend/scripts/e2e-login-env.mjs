// 격리 시험용 로그인 값을 만들어 `이름=값` 줄로 낸다. 원문은 시험이 입력하고 서버는 해시와 저장소를 쓴다(운영과 같은 방식).
// 사용: node scripts/e2e-login-env.mjs <새로 만들 폴더의 절대 경로>
import { randomBytes } from "node:crypto";
import { mkdirSync } from "node:fs";
import { join } from "node:path";

import { hashAdminPassword } from "@kor-travel/ui/admin-password";
import { initializePasswordStore } from "@kor-travel/ui/admin-password-rotation";

const directory = process.argv[2];
if (!directory) throw new Error("저장소를 만들 폴더의 절대 경로를 주세요.");
process.umask(0o077);
mkdirSync(directory);
const store = join(directory, "password.sqlite");
initializePasswordStore(store, "admin");
const password = randomBytes(16).toString("hex");
console.log([
  "TRANSPORT_UI_USER=admin",
  "TRANSPORT_UI_TRUSTED_PROXY_HOPS=1",
  `TRANSPORT_UI_PASSWORD_DB=${store}`,
  `E2E_TRANSPORT_UI_PASSWORD=${password}`,
  `TRANSPORT_UI_PASSWORD=${await hashAdminPassword(password)}`,
  `TRANSPORT_UI_SESSION_SECRET=${randomBytes(32).toString("hex")}`,
].join("\n"));
