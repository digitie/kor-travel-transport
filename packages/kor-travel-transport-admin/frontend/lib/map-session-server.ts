import { NextResponse, type NextRequest } from "next/server";

export type MapClient = "fuel" | "ev";
const authOrigin = "https://pinvi-api.digitie.mywire.org";
const noStore = { "cache-control": "no-store" };

export function mapCookie(req: NextRequest, client: MapClient): string | undefined {
  const prefix = "__Host-kt-" + client + "=";
  const matching = (req.headers.get("cookie") || "").split(";").map(v => v.trim()).filter(v => v.startsWith(prefix));
  if (matching.length === 1 && /^[A-Za-z0-9._~-]{20,512}$/.test(matching[0].slice(prefix.length))) return matching[0];
}

export function authError(status: number) {
  return new NextResponse(null, { status, headers: noStore });
}

export async function verifyFuelSession(req: NextRequest) {
  const cookie = mapCookie(req, "fuel");
  const authorization = req.headers.get("authorization");
  const credentials = new Headers();
  if (authorization && /^Bearer [A-Za-z0-9_-]{43}$/.test(authorization) && !req.headers.has("cookie")) {
    credentials.set("authorization", authorization);
  } else if (cookie && !authorization) {
    credentials.set("cookie", cookie);
  } else {
    return authError(401);
  }
  try {
    const result = await fetch(authOrigin + "/map-auth/fuel/check", {
      headers: credentials, cache: "no-store", redirect: "error",
      signal: AbortSignal.any([req.signal, AbortSignal.timeout(5000)]),
    });
    await result.body?.cancel();
    if (result.status === 204) return null;
    return authError(result.status === 401 ? 401 : 503);
  } catch {
    return authError(503);
  }
}

async function payload(req: NextRequest) {
  if (req.headers.get("content-type")?.split(";")[0].trim().toLowerCase() !== "application/json") return;
  const reader = req.body?.getReader();
  if (!reader) return;
  const bytes = new Uint8Array(2048);
  let offset = 0;
  try {
    for (;;) {
      const {value, done} = await reader.read();
      if (done) return new TextDecoder().decode(bytes.subarray(0, offset));
      if (offset + value.length > bytes.length) return;
      bytes.set(value, offset);
      offset += value.length;
    }
  } finally {
    await reader.cancel();
  }
}

// 인증 경로와 대상은 호스트나 전달 헤더에서 추론하지 않는다.
export async function proxyMapAuth(req: NextRequest, client: string, action: string) {
  if ((client !== "fuel" && client !== "ev") || process.env.TRANSPORT_UI_MODE !== client
      || !["start","exchange","session","logout"].includes(action) || req.nextUrl.search) return authError(404);
  const post = action !== "session";
  if (req.method !== (post ? "POST" : "GET")) return authError(405);
  const origin = "https://" + client + ".digitie.mywire.org";
  if ((post || req.headers.has("origin")) && req.headers.get("origin") !== origin) return authError(403);
  const headers = new Headers({ accept: "application/json", origin });
  if (post) headers.set("content-type", "application/json");
  const cookie = mapCookie(req, client);
  if (cookie) headers.set("cookie", cookie);
  if (!cookie && action === "session") return authError(401);
  try {
    const body = post ? await payload(req) : undefined;
    if (post && !body) return authError(400);
    const response = await fetch(authOrigin + "/map-auth/" + client + "/" + action, {
      method: req.method, body, headers, cache: "no-store", redirect: "error",
      signal: AbortSignal.any([req.signal, AbortSignal.timeout(10000)]),
    });
    const out = new Headers(noStore);
    if (action === "exchange" || action === "logout") {
      const values = response.headers.getSetCookie().filter(value => value.startsWith("__Host-kt-" + client + "="));
      if (values.length === 1) out.append("set-cookie", values[0]);
      else if (response.ok && action === "exchange") return authError(502);
    }
    if (!response.ok || response.status === 204) {
      await response.body?.cancel();
      return new NextResponse(null, { status: response.status, headers: out });
    }
    const data = await response.json();
    if (action === "start" && typeof data?.authorize_url === "string") {
      return NextResponse.json({ authorize_url: data.authorize_url }, { headers: out });
    }
    if (data?.authenticated !== true) return authError(502);
    return NextResponse.json({ authenticated: true, remember_me: data.remember_me === true }, { headers: out });
  } catch {
    return authError(503);
  }
}
