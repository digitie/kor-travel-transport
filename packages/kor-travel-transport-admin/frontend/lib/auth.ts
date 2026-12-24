import type { SessionVerification } from "@kor-travel/ui/admin-session";
import { NextResponse, type NextRequest } from "next/server";

import { adminAccounts, adminSession } from "./session";

/** 로그인한 계정. 권한은 `admin`(관리자)과 `operator`(운영자)이고 요청마다 저장소에서 읽는다. */
export type Admin = { actor: string; roles: string[] };
type Denial = { status: number; code: string; detail: string };

const UNAVAILABLE: Denial = { status: 503, code: "SESSION_UNAVAILABLE", detail: "로그인 상태를 확인하지 못했습니다. 잠시 뒤 다시 시도해 주세요." };
const DENIALS: Record<Exclude<SessionVerification["status"], "valid">, Denial> = {
  invalid: { status: 401, code: "SESSION_REQUIRED", detail: "로그인이 필요합니다." },
  password_change: { status: 403, code: "PASSWORD_CHANGE_REQUIRED", detail: "임시 비밀번호를 먼저 바꿔 주세요." },
  misconfigured: UNAVAILABLE,
  unavailable: UNAVAILABLE,
};

/** 요청의 세션과 계정을 확인한다. 로그인하지 않았거나 확인하지 못했으면 거절할 이유를 준다. */
export async function requestAdmin(request: NextRequest): Promise<Admin | { denied: Denial }> {
  const session = adminSession();
  if (!session.readCookie(request)) return { denied: DENIALS.invalid };
  const verified = await session.verifyRequest(request);
  if (verified.status !== "valid") return { denied: DENIALS[verified.status] };
  try {
    const account = adminAccounts().current(verified.subject);
    return account ? { actor: account.username, roles: account.roles } : { denied: DENIALS.invalid };
  } catch {
    return { denied: UNAVAILABLE };
  }
}

/** `requestAdmin`과 같고, 거절은 바로 돌려줄 응답으로 준다. */
export async function requireAdmin(request: NextRequest): Promise<Admin | NextResponse> {
  const admin = await requestAdmin(request);
  if (!("denied" in admin)) return admin;
  const { status, code, detail } = admin.denied;
  return NextResponse.json({ detail, code }, { status, headers: { "cache-control": "no-store, private" } });
}
