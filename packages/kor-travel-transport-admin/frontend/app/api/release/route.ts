import { NextRequest, NextResponse } from "next/server";

import { requireAdmin } from "@/lib/auth";

export const dynamic = "force-dynamic";

// 배포 candidate와 실제 실행 이미지를 대조하는 live E2E 전용 인증 API다.
export async function GET(request: NextRequest) {
  const admin = await requireAdmin(request);
  if (admin instanceof NextResponse) return admin;
  return NextResponse.json({ releaseSha: process.env.TRANSPORT_ADMIN_RELEASE_SHA ?? "unknown" }, {
    headers: { "cache-control": "no-store, private" },
  });
}
