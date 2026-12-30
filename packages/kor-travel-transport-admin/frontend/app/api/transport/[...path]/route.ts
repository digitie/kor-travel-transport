import { createHmac } from "node:crypto";

import { NextRequest, NextResponse } from "next/server";

import { requireAdmin } from "@/lib/auth";
import { opsAdminToken } from "@/lib/ops-admin";
import { isAllowedOrigin } from "@/lib/origin";
import { fetchNoStore, transportUpstreamUrl } from "@/lib/upstream";

/** backend `admin_lane_proof`와 같은 값: HMAC-SHA256(TRANSPORT_ADMIN_WRITE_TOKEN, "places-admin-lane") hex.
 * 토큰이 32자 미만이면(다른 관리 경로와 같은 조건) 아무것도 보내지 않는다. */
function placesAdminLaneProof(): string | null {
  const token = process.env.TRANSPORT_ADMIN_WRITE_TOKEN ?? "";
  if (Buffer.byteLength(token, "utf8") < 32) return null;
  return createHmac("sha256", token).update("places-admin-lane").digest("hex");
}

/** 관리 쓰기 토큰이나 브라우저가 보낸 헤더는 데이터 경로로 전달하지 않는다. */
function readProof() {
  const token = opsAdminToken();
  return token ? createHmac("sha256", token).update("transport-admin-read-v1").digest("hex") : null;
}

export async function GET(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  const admin = await requireAdmin(request);
  if (admin instanceof NextResponse) return admin;
  const { path } = await context.params; const target = transportUpstreamUrl(path, request.nextUrl.searchParams);
  if (!target) return NextResponse.json({ detail: "허용되지 않은 transport API 경로입니다." }, { status: 404 });
  const proof = readProof();
  if (!proof) return NextResponse.json({ detail: "관리 API가 설정되지 않았습니다." }, { status: 503 });
  if (request.nextUrl.searchParams.has("key")) return NextResponse.json({ detail: "외부 키를 사용할 수 없습니다." }, { status: 403 });
  // 장소 지도와 충전소 목록은 backend 입장 제한이 관리 화면 몫(공개 요청과 따로 센다)으로 세도록 관리 줄 증명을 붙인다.
  // 쓰기 토큰(백업 복원까지 할 수 있다) 자체는 보내지 않고 그것에서 파생한 HMAC만 보낸다. 다른 읽기 경로에는 붙이지 않는다.
  const laneProof = ["transport/features/places", "transport/ev/stations", "transport/ev/map", "transport/ev/search"].includes(path.join("/")) ? placesAdminLaneProof() : null;
  try {
    // 브라우저가 이전 지도 조회를 취소하면(request.signal) upstream 요청·본문 스트림도 함께 끊는다. 30초 상한은 그대로다.
    const response = await fetchNoStore(target, { redirect: "error", headers: { "x-transport-read-proof": proof, accept: request.headers.get("accept") ?? "application/json", "x-request-id": request.headers.get("x-request-id") ?? "", ...(laneProof ? { "x-transport-places-lane": laneProof } : {}) }, signal: request.signal });
    const retryAfter = response.headers.get("retry-after");
    // 장소 지도 목록 200의 실제 적용 limit(backend가 붙인다). 없으면 넘기지 않는다.
    const limitApplied = response.headers.get("x-limit-applied");
    return new NextResponse(response.body, { status: response.status, headers: { "cache-control": "no-store, private", "content-type": response.headers.get("content-type") ?? "application/json", "retry-after": retryAfter ?? "", "x-request-id": response.headers.get("x-request-id") ?? "", ...(limitApplied ? { "x-limit-applied": limitApplied } : {}) } });
  } catch { return NextResponse.json({ detail: "transport API에 연결하지 못했습니다." }, { status: 502, headers: { "cache-control": "no-store, private" } }); }
}

/** 요금 계산만 허용한다. 수집·DB 변경을 수행하는 admin POST는 중계하지 않는다. */
export async function POST(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  const noStore = { "cache-control": "no-store, private" };
  const admin = await requireAdmin(request);
  if (admin instanceof NextResponse) return admin;
  const { path } = await context.params;
  if (path.join("/") !== "fees/calculate") return NextResponse.json({ detail: "허용되지 않은 transport API 경로입니다." }, { status: 404, headers: noStore });
  if (!isAllowedOrigin(request)) return NextResponse.json({ detail: "허용되지 않은 요청입니다." }, { status: 403, headers: noStore });
  if (request.headers.get("content-type")?.split(";")[0].trim().toLowerCase() !== "application/json") return NextResponse.json({ detail: "JSON 요청이 필요합니다." }, { status: 415, headers: noStore });
  // 계산 요청은 작고 정형화되어 있다. 크기는 선언값과 실제 스트림 모두 제한한다.
  const declared = Number(request.headers.get("content-length") ?? 0);
  if (declared > 4096) return NextResponse.json({ detail: "요청이 너무 큽니다." }, { status: 413, headers: noStore });
  const proof = readProof();
  if (!proof) return NextResponse.json({ detail: "관리 API가 설정되지 않았습니다." }, { status: 503, headers: noStore });
  const reader = request.body?.getReader();
  let size = 0; const chunks: Uint8Array[] = [];
  try {
    if (reader) while (true) {
      const { value, done } = await reader.read(); if (done) break;
      size += value.byteLength;
      if (size > 4096) { await reader.cancel(); return NextResponse.json({ detail: "요청이 너무 큽니다." }, { status: 413, headers: noStore }); }
      chunks.push(value);
    }
    const body = new Uint8Array(size); let offset = 0;
    for (const chunk of chunks) { body.set(chunk, offset); offset += chunk.byteLength; }
    JSON.parse(new TextDecoder().decode(body));
    // GET allowlist에 fees를 추가하지 않고, 이 단일 계산 경로만 같은 내부 origin에 연결한다.
    const base = transportUpstreamUrl(["airports"], new URLSearchParams());
    if (!base) throw new Error("설정 오류");
    const target = new URL("fees/calculate", base);
    const response = await fetchNoStore(target, { method: "POST", redirect: "error", headers: { "x-transport-read-proof": proof, accept: "application/json", "content-type": "application/json" }, body });
    return new NextResponse(response.body, { status: response.status, headers: { ...noStore, "content-type": response.headers.get("content-type") ?? "application/json" } });
  } catch (error) {
    return NextResponse.json({ detail: error instanceof SyntaxError ? "유효한 JSON 요청이 필요합니다." : "transport API에 연결하지 못했습니다." }, { status: error instanceof SyntaxError ? 400 : 502, headers: noStore });
  } finally { reader?.releaseLock(); }
}
