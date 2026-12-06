import { readBounded } from "@/lib/bounded-stream";
import { NextRequest, NextResponse } from "next/server";

export async function POST(request: NextRequest) {
  if (process.env.TRANSPORT_UI_MODE !== "fuel") return new NextResponse(null, { status: 404 });
  if (request.nextUrl.search) return new NextResponse(null, { status: 400 });
  if (request.headers.get("content-type")?.split(";")[0].trim().toLowerCase() !== "application/json") {
    return new NextResponse(null, { status: 415 });
  }
  let body: string;
  try {
    body = await readBounded(request.body, 1024);
  } catch {
    return new NextResponse(null, { status: 400 });
  }
  try {
    const target = new URL("/v1/transport/fuel/nearby", process.env.BACKEND_INTERNAL_URL ?? "http://127.0.0.1:12307");
    const response = await fetch(target, {
      method: "POST", body, headers: { "content-type": "application/json", accept: "application/json" },
      credentials: "omit", cache: "no-store", redirect: "error",
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(30_000)]),
    });
    const headers = new Headers({ "content-type": "application/json", "cache-control": "no-store" });
    const retry = response.headers.get("retry-after");
    if (retry) headers.set("retry-after", retry);
    return new NextResponse(response.ok ? await readBounded(response.body, 256 * 1024) : null, { status: response.status, headers });
  } catch {
    return new NextResponse(null, { status: 502 });
  }
}
