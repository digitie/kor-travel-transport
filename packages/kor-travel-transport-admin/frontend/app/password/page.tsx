import { AdminFirstPasswordPage } from "@kor-travel/ui/settings-accounts";
import type { Metadata } from "next";

import { LOGIN_BRAND, RAIL_SERVICE } from "@/components/admin-nav";

export const metadata: Metadata = { title: "새 비밀번호" };

/** 임시 비밀번호로 로그인한 계정이 먼저 오는 화면. 공개 경로가 아니다. */
export default function PasswordPage() {
  return <AdminFirstPasswordPage brand={LOGIN_BRAND} railService={RAIL_SERVICE} />;
}
