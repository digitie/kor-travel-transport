import { execFile } from "node:child_process";
import { promisify } from "node:util";

// Playwright는 spec을 CommonJS로 바꿔 읽어 ESM 전용인 `@kor-travel/ui/admin-session`(과 이를 쓰는 `lib/session`)을 부르지 못한다.
// 별도 Node 프로세스에서 같은 공용 함수로 서명한다. audience는 `lib/session.ts`와 같아야 하며, 다르면 로그인 화면으로 돌아가 시험이 실패한다.
const ISSUE = `
import { createAdminSession, createMemoryRevocationStore } from "@kor-travel/ui/admin-session";
const session = createAdminSession({
  audience: "kor-travel-transport-admin-ui", cookieName: "kor_travel_transport_admin_session",
  secret: () => process.env.TRANSPORT_UI_SESSION_SECRET, allowWeakSecret: true, ttlSeconds: 28800, bindUserAgent: false,
  expectedSubject: () => process.env.TRANSPORT_UI_USER?.trim() || "admin", revocations: createMemoryRevocationStore({ key: "e2e" }),
});
process.stdout.write(await session.issue(process.env.TRANSPORT_UI_USER?.trim() || "admin"));
`;

/** 화면 진입 검사를 통과하는 세션 값. 시험 서버와 같은 `TRANSPORT_UI_SESSION_SECRET`으로 서명한다. */
export async function adminSessionValue() {
  const { stdout } = await promisify(execFile)(process.execPath, ["--input-type=module", "-e", ISSUE], { cwd: __dirname });
  return stdout;
}
