import { NextResponse, type NextRequest } from "next/server";

import { authError, authOrigin, mapCookie, payload, type MapClient } from "@/lib/map-session-server";

const CAR = /^cars\/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const allowed = (method: string, path: string) => path === "" ? method === "GET" || method === "DELETE"
  : CAR.test(path) ? method === "PATCH" : method === "POST" && ["connect", "finish", "refresh"].includes(path);

/** 공개 Fuel·EV 웹의 내 차. 전용 로그인 쿠키 하나만 backend로 보낸다. 관리 화면에서는 늘 404다. */
export async function proxyMyCar(req: NextRequest, path: string) {
  const client = process.env.TRANSPORT_UI_MODE;
  if ((client !== "fuel" && client !== "ev") || req.nextUrl.search || !allowed(req.method, path)) return authError(404);
  const origin = `https://${client satisfies MapClient}.digitie.mywire.org`;
  const cookie = mapCookie(req, client);
  if (!cookie || ((req.method !== "GET" || req.headers.has("origin")) && req.headers.get("origin") !== origin)) return authError(404);
  const headers = new Headers({ accept: "application/json", cookie, origin });
  try {
    let body: string | undefined;
    if (req.method === "POST" || req.method === "PATCH") {
      body = await payload(req);
      if (!body) return authError(400);
      headers.set("content-type", "application/json");
    }
    // 처음 읽을 때는 현대자동차를 여러 번 부른다. backend가 12초 안에 답한다.
    const response = await fetch(`${authOrigin}/v1/my-car/${client}${path && `/${path}`}`, {
      method: req.method, body, headers, cache: "no-store", redirect: "error", signal: AbortSignal.timeout(30_000),
    });
    const out = new Headers({ "cache-control": "no-store" });
    const retry = response.headers.get("retry-after");
    if (retry) out.set("retry-after", retry);
    if (!response.ok || response.status === 204) {
      await response.body?.cancel();
      return new NextResponse(null, { status: response.status, headers: out });
    }
    return NextResponse.json(await response.json(), { headers: out });
  } catch {
    return authError(503);
  }
}
