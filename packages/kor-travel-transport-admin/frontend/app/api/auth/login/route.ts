import { verifyAdminPassword } from "@kor-travel/ui/admin-password";
import { NextRequest, NextResponse } from "next/server";

import { isAllowedOrigin } from "@/lib/origin";
import { sanitizeLocalPath } from "@/lib/navigation";
import { loginClientKey, loginRateLimited, verifyLoginAttempt } from "@/lib/rate-limit";
import { SESSION_COOKIE, SESSION_MAX_AGE, adminUsername, configuredPassword, createSessionValue, loginIsConfigured } from "@/lib/session";

function equal(left: string, right: string) {
  const a = new TextEncoder().encode(left); const b = new TextEncoder().encode(right); let difference = a.length ^ b.length;
  for (let index = 0; index < Math.max(a.length, b.length); index += 1) difference |= (a[index % a.length] ?? 0) ^ (b[index % b.length] ?? 0);
  return difference === 0;
}

async function passwordMatches(password: string) {
  const configured = configuredPassword();
  // 기존 필수 설정 안에서 해시 형식을 구분한다. 손상된 해시 자체를 암호로 허용하지 않는다.
  if (configured.startsWith("pbkdf2_sha256$")) {
    return password.length > 0 && verifyAdminPassword(password, configured);
  }
  return equal(password, configured);
}

export async function POST(request: NextRequest) {
  if (!isAllowedOrigin(request)) return NextResponse.json({ detail: "허용되지 않은 요청입니다." }, { status: 403 });
  if (!loginIsConfigured()) return NextResponse.json({ detail: "로그인 환경변수가 안전하게 설정되지 않았습니다." }, { status: 503 });
  const key = loginClientKey(request.headers);
  const tooManyAttempts = () => NextResponse.json({ detail: "로그인 시도가 너무 많습니다. 잠시 후 다시 시도하세요." }, { status: 429 });
  if (loginRateLimited(key)) return tooManyAttempts();
  const body = await request.json().catch(() => null) as { username?: unknown; password?: unknown; next?: unknown } | null;
  const username = typeof body?.username === "string" ? body.username : ""; const password = typeof body?.password === "string" ? body.password : "";
  const valid = await verifyLoginAttempt(key, async () => {
    const validPassword = await passwordMatches(password);
    return equal(username, adminUsername()) && validPassword;
  });
  if (valid === null) return tooManyAttempts();
  if (!valid) return NextResponse.json({ detail: "아이디 또는 비밀번호가 올바르지 않습니다." }, { status: 401 });
  const next = sanitizeLocalPath(body?.next); const response = NextResponse.json({ next });
  response.cookies.set(SESSION_COOKIE, await createSessionValue(adminUsername()), { httpOnly: true, maxAge: SESSION_MAX_AGE, path: "/", sameSite: "strict", secure: process.env.NODE_ENV === "production" });
  return response;
}
