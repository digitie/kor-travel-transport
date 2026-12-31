import { createHmac } from "node:crypto";
import type { NextRequest } from "next/server";

import { checkParkingSession, internalOrigin } from "@/lib/parking-auth.server";
import { parkingMethod, parkingQueries } from "@/lib/parking-web-paths";

const feeFields = new Set(["airport_code", "parking_lot_id", "vehicle_size", "entry_at", "exit_at"]);
const feeLimit = 4096;

function validQuery(query: URLSearchParams, allowed: ReadonlySet<string>) {
  const seen = new Set<string>();
  for (const [name, value] of query) {
    if (seen.has(name) || !allowed.has(name) || !/^[A-Za-z0-9-]{1,32}$/.test(value)) return false;
    seen.add(name);
  }
  return true;
}

function sameOrigin(request: NextRequest) {
  const origin = request.headers.get("origin");
  const site = request.headers.get("sec-fetch-site");
  if (site && site !== "same-origin") return false;
  if (!origin) return request.method === "GET";
  if (!/^https?:\/\/[^/\s,]+$/.test(origin)) return false;
  return (process.env.TRANSPORT_PARKING_WEB_ORIGINS ?? "").split(",").some(value => value.trim() === origin);
}

async function feeBody(request: NextRequest) {
  const type = request.headers.get("content-type")?.split(";")[0].trim().toLowerCase();
  if (type !== "application/json" || request.headers.has("content-encoding")) return null;
  if (Number(request.headers.get("content-length")) > feeLimit) return null;
  const reader = request.body?.getReader();
  if (!reader) return null;
  const bytes = new Uint8Array(feeLimit);
  let used = 0;
  let timeout = false;
  const timer = setTimeout(() => { timeout = true; void reader.cancel().catch(() => {}); }, 5000);
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (timeout) return null;
      if (done) break;
      if (used + value.length > feeLimit) return null;
      bytes.set(value, used);
      used += value.length;
    }
    const body = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes.subarray(0, used)));
    if (!body || typeof body !== "object" || Array.isArray(body)) return null;
    if (Object.keys(body).some(name => !feeFields.has(name))) return null;
    return JSON.stringify(body);
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
    void reader.cancel().catch(() => {});
  }
}

type ParkingRequest = { headers: Headers; body?: string } | { status: 400 | 401 | 403 | 404 | 503 };

export async function parkingRequest(request: NextRequest, path: string, base: string): Promise<ParkingRequest | null> {
  // 배포 확인은 주차 권한과 독립적이다. 자격을 읽거나 요청 헤더를 복사하지 않는다.
  if (path === "health") {
    if (request.method !== "GET" || request.nextUrl.pathname !== "/api/backend/health") return { status: 404 };
    return { headers: new Headers({ accept: "application/json", "x-transport-listener": "public" }) };
  }
  const fields = parkingQueries.get(path);
  const token = process.env.TRANSPORT_PARKING_WEB_TOKEN;
  if (!fields) {
    if (token) return { status: 404 };
    const denied = await checkParkingSession(base, request.headers);
    return denied ? { status: denied } : null;
  }
  const fee = path === "v1/fees/calculate";
  if (request.method !== parkingMethod(path) || request.nextUrl.pathname !== "/api/backend/" + path) {
    return { status: 404 };
  }
  if (!token || !/^[ -~]{32,}$/.test(token) || token.trim() !== token || !internalOrigin(base)) return { status: 503 };
  if (!sameOrigin(request) || !validQuery(request.nextUrl.searchParams, fields)) return { status: 403 };
  if ([...request.headers.keys()].some(name => name.startsWith("x-transport-") || name.startsWith("x-kor-travel-")
    || name === "authorization" || name === "x-ktt-api-key" || name === "x-http-method-override")) {
    return { status: 403 };
  }
  const body = fee ? await feeBody(request) : undefined;
  if (body === null) return { status: 400 };
  const denied = await checkParkingSession(base, request.headers);
  if (denied) return { status: denied };
  // Host, 전달 헤더, 쿠키, 외부 키와 요청자가 지정한 응답 형식을 모두 버린다.
  const headers = new Headers({
    accept: "application/json",
    "x-transport-listener": "public",
    "x-transport-read-proof": createHmac("sha256", token).update("transport-parking-web-v1").digest("hex"),
  });
  if (fee) headers.set("content-type", "application/json");
  return { headers, body };
}
