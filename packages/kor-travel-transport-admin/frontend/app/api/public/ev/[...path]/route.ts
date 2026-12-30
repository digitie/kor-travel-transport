import { authError, mapCookie } from "@/lib/map-session-server";
import { readBoundedText } from "@kor-travel/ui/admin-request";
import { NextResponse, type NextRequest } from "next/server";

const bounds = ["min_lon", "min_lat", "max_lon", "max_lat"];
const listKeys = new Set(["q", "limit", "offset", "generation", ...bounds]);
const headers = { "cache-control": "no-store", "x-content-type-options": "nosniff" };

const mapKeys = new Set(["zoom", "speed", "center_lon", "center_lat", ...bounds]);
const number = /^-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/;
const speeds = /^(?:slow|fast|rapid)(?:,(?:slow|fast|rapid)){0,2}$/;

const oldNames = /^(min|max|center)_(lon|lat)(?:gitude|itude)$/;

/** 배포 전에 열어 둔 화면은 옛 이름(`min_longitude` 등)으로 묻는다. 옛 이름만 오면 새 이름으로 바꾸고, 섞여 오면 null이다. */
function currentNames(search: URLSearchParams) {
  const keys = [...search.keys()];
  if (!keys.some(key => oldNames.test(key))) return search;
  if (keys.some(key => /_(?:lon|lat)$/.test(key))) return null;
  return new URLSearchParams([...search].map(([key, value]) => [key.replace(oldNames, "$1_$2"), value]));
}

/** 지도와 검색의 질의. 범위의 순서와 값은 뒤에서 한 번 더 확인한다. */
function validRead(search: URLSearchParams, map: boolean) {
  if (search.size !== new Set(search.keys()).size) return false;
  const speed = search.get("speed");
  if (speed !== null && !speeds.test(speed)) return false;
  if (!map) {
    const q = search.get("q") ?? "";
    return [...search.keys()].every(key => key === "q" || key === "speed")
      && [...q.trim()].length >= 2 && [...q].length <= 100 && !q.includes("\0");
  }
  return [...search.keys()].every(key => mapKeys.has(key)) && /^(?:[4-9]|1\d|20)$/.test(search.get("zoom") ?? "")
    && bounds.every(key => number.test(search.get(key) ?? ""))
    && search.has("center_lon") === search.has("center_lat")
    && ["center_lon", "center_lat"].every(key => !search.has(key) || number.test(search.get(key)!));
}

function validQuery(search: URLSearchParams, list: boolean) {
  if (search.size !== new Set(search.keys()).size) return false;
  for (const [key, value] of search) {
    if (key === "generation") {
      if (!/^[0-9a-f]{64}$/.test(value)) return false;
    } else if (!list || !listKeys.has(key)) return false;
  }
  const q = search.get("q") ?? "";
  if ([...q].length > 100 || q.includes("\0")) return false;
  const limit = search.get("limit") ?? "100";
  const offset = search.get("offset") ?? "0";
  if (!/^\d+$/.test(limit) || Number(limit) < 1 || Number(limit) > 1000
    || !/^\d+$/.test(offset) || Number(offset) > 10_000_000) return false;
  if (!bounds.some(key => search.has(key))) return true;
  const values = bounds.map(key => search.get(key) ?? "");
  if (!values.every(value => number.test(value))) return false;
  const [west, south, east, north] = values.map(Number);
  return west >= -180 && west <= east && east <= 180 && south >= -90 && south <= north && north <= 90;
}

export async function GET(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  if (process.env.TRANSPORT_UI_MODE !== "ev") return new NextResponse(null, { status: 404 });
  const { path } = await context.params;
  const health = path.length === 1 && path[0] === "health";
  const list = path.length === 1 && path[0] === "stations";
  const detail = path.length === 2 && path[0] === "stations" && /^[A-Za-z0-9_-]{1,64}$/.test(path[1]);
  const map = path.length === 1 && path[0] === "map";
  const found = path.length === 1 && path[0] === "search";
  if (!health && !list && !detail && !map && !found) return new NextResponse(null, { status: 404 });
  const search = currentNames(request.nextUrl.searchParams);
  if (!search || (health ? search.size !== 0 : map || found ? !validRead(search, map) : !validQuery(search, list))) {
    return new NextResponse(null, { status: 422, headers });
  }

  try {
    // 관리자 백엔드로 직접 우회하지 않는다. 공개 게이트웨이로만 새 요청을 보낸다.
    const base = process.env.BACKEND_INTERNAL_URL ?? "http://127.0.0.1:12309";
    if (!/^http:\/\/127\.0\.0\.1:12309\/?$/.test(base)) throw new Error("충전소 게이트웨이 주소 오류");
    const target = new URL(health ? "/readyz" : "/v1/transport/ev/" + path.join("/"), base);
    target.search = search.toString();
    const cookie = health ? undefined : mapCookie(request, "ev");
    if (!health && !cookie) return authError(401);
    const response = await fetch(target, {
      headers: { ...(cookie ? { cookie } : {}), accept: "application/json", "accept-encoding": "identity" },
      credentials: "omit", redirect: "error", cache: "no-store",
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(30_000)]),
    });
    if (!response.ok) {
      const output = new Headers(headers);
      const requestId = response.headers.get("x-request-id");
      if (requestId) output.set("x-request-id", requestId);
      if (response.status === 503) {
        const text = await readBoundedText(response, 64 * 1024);
        if (text && text.trimStart().startsWith("{") && JSON.parse(text)?.code === "EXPORT_NO_HISTORY") {
          return NextResponse.json({ code: "EXPORT_NO_HISTORY" }, { status: 503, headers: output });
        }
      } else await response.body?.cancel();
      const retry = response.headers.get("retry-after");
      if (retry && /^\d+$/.test(retry)) output.set("retry-after", retry);
      return new NextResponse(null, { status: response.status, headers: output });
    }
    const body = await readBoundedText(response, 16 * 1024 * 1024);
    if (body === null || !response.headers.get("content-type")?.startsWith("application/json")) {
      throw new Error("충전소 응답 오류");
    }
    return new NextResponse(body, { headers: { ...headers, "content-type": "application/json" } });
  } catch {
    return new NextResponse(null, { status: 502, headers });
  }
}
