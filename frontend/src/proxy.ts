import { NextResponse, type NextRequest } from "next/server";

import { parkingMethod } from "@/lib/parking-web-paths";

// rewrite 이전에 공개 경로를 확정한다. 설정 누락이나 구 API와의 교체 중에도
// 일반 프록시·원본 이력·직접 Pages API가 공개 화면의 우회 경로가 되지 않는다.
export function proxy(request: NextRequest) {
  const prefix = "/api/backend/";
  const { pathname } = request.nextUrl;
  if (pathname.startsWith(prefix) && parkingMethod(pathname.slice(prefix.length)) === request.method) {
    return NextResponse.next();
  }
  return NextResponse.json({ detail: "허용되지 않은 요청입니다." }, {
    status: 404, headers: { "cache-control": "no-store" },
  });
}

export const config = { matcher: ["/api/:path*"] };
