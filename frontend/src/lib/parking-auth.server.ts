const origin = "https://pr.digitie.mywire.org";
const prefix = "/map-auth/parking/";
const cookieName = "__Host-kt-parking";
const noStore = { "cache-control": "no-store", "referrer-policy": "no-referrer" };

export function internalOrigin(base: string) {
  try {
    const url = new URL(base);
    return url.origin === base && url.protocol === "http:" && ["127.0.0.1", "backend", "localhost"].includes(url.hostname);
  } catch {
    return false;
  }
}

function authHeaders(source: Headers) {
  const headers = new Headers();
  const incoming = source.get("origin");
  if (incoming !== null) headers.set("origin", incoming);
  const cookies = (source.get("cookie") ?? "").split(";").map(item => item.trim())
    .filter(item => item.split("=", 1)[0].trim() === cookieName);
  if (cookies.length === 1 && /^__Host-kt-parking=[A-Za-z0-9_-]{43}$/.test(cookies[0])) {
    headers.set("cookie", cookies[0]);
  }
  return headers;
}

// 검증 요청에는 원 요청의 출처와 주차 세션만 사용한다. 서버 증명은 이후 데이터 요청 전용이다.
export async function checkParkingSession(base: string, source: Headers): Promise<401 | 503 | null> {
  if (!internalOrigin(base)) return 503;
  const headers = authHeaders(source);
  if (!headers.has("cookie") || source.has("authorization")) return 401;
  try {
    const response = await fetch(base + prefix + "check", {
      method: "GET", headers, cache: "no-store", redirect: "error", signal: AbortSignal.timeout(5000),
    });
    await response.body?.cancel();
    if (response.status === 204) return null;
    return response.status === 401 ? 401 : 503;
  } catch {
    return 503;
  }
}

function error(status: number) {
  return new Response(null, { status, headers: noStore });
}

async function jsonBody(request: Request) {
  const reader = request.body?.getReader();
  if (!reader || request.headers.has("content-encoding") ||
      request.headers.get("content-type")?.split(";")[0].trim().toLowerCase() !== "application/json") return;
  const buffer = new Uint8Array(2048);
  let offset = 0;
  let expired = false;
  const timer = setTimeout(() => { expired = true; void reader.cancel().catch(() => {}); }, 5000);
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (expired) return;
      if (done) return new TextDecoder("utf-8", { fatal: true }).decode(buffer.subarray(0, offset));
      if (offset + value.length > buffer.length) return;
      buffer.set(value, offset);
      offset += value.length;
    }
  } finally {
    clearTimeout(timer);
    void reader.cancel().catch(() => {});
  }
}

export async function proxyParkingAuth(request: Request, action: string, base: string) {
  const url = new URL(request.url);
  if (!["start", "exchange", "session", "logout"].includes(action) ||
      url.pathname !== prefix + action || url.search) return error(404);
  const post = action !== "session";
  if (request.method !== (post ? "POST" : "GET")) return error(405);
  if (!internalOrigin(base)) return error(503);
  const headers = authHeaders(request.headers);
  const site = request.headers.get("sec-fetch-site");
  if (request.headers.has("authorization") || (site && site !== "same-origin") ||
      ((post || headers.has("origin")) && headers.get("origin") !== origin)) return error(403);
  if (action === "session") {
    const denied = await checkParkingSession(base, headers);
    if (denied) return error(denied);
  }
  if (action === "logout" && !headers.has("cookie")) return error(401);
  try {
    const body = post ? await jsonBody(request) : undefined;
    if (post && !body) return error(400);
    if (post) headers.set("content-type", "application/json");
    const result = await fetch(base + prefix + action, {
      method: request.method, headers, body, redirect: "error", cache: "no-store",
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(10000)]),
    });
    if (result.status !== (action === "logout" ? 204 : 200)) {
      await result.body?.cancel();
      return error([400, 401, 403, 422, 429].includes(result.status) ? result.status : 503);
    }
    const out = new Headers(noStore);
    if (action === "exchange" || action === "logout") {
      const cookies = result.headers.getSetCookie().filter(value => value.startsWith(cookieName + "="));
      if (cookies.length !== 1) return error(502);
      out.set("set-cookie", cookies[0]);
    }
    if (action === "logout") return new Response(null, { status: 204, headers: out });
    const data = await result.json();
    if (action === "start") {
      if (typeof data?.authorize_url !== "string") return error(502);
      return Response.json({ authorize_url: data.authorize_url }, { headers: out });
    }
    if (data?.authenticated !== true || typeof data.remember_me !== "boolean") return error(502);
    return Response.json({ authenticated: true, remember_me: data.remember_me }, { headers: out });
  } catch {
    return error(503);
  }
}
