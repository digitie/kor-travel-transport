import { MapSession } from "@/components/map-session";
import { BackDismissRoot } from "@kor-travel/ui/back-dismiss";
import type { Metadata } from "next";
import type { ReactNode } from "react";

import { AdminShell } from "@/components/admin-shell";
import { ConfirmDialogProvider } from "@/components/confirm-dialog";
import { Toaster } from "@/components/ui/sonner";

// 본문·UI 서체는 공용 tokens의 Pretendard 스택이다. Geist Mono는 next/font/google이 빌드 때 네트워크를 요구해 뺐다.
import "@kor-travel/tokens/font.css";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "kor-travel-transport admin", template: "%s · kor-travel-transport admin" },
  description: "국내 여행 통합 교통정보 운영 화면. 내부 전용 관리 콘솔.",
};

export default function RootLayout({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <html lang="ko" className="font-sans">
      <body>
        {/* 로그 화면의 창을 뒤로 가기로 닫는다. 앱 라우터보다 먼저 popstate를 받도록 맨 앞에 둔다. */}
        <BackDismissRoot />
        <ConfirmDialogProvider>
          {(process.env.TRANSPORT_UI_MODE === "fuel" || process.env.TRANSPORT_UI_MODE === "ev") ? <MapSession client={process.env.TRANSPORT_UI_MODE}>{children}</MapSession> : <AdminShell>{children}</AdminShell>}
        </ConfirmDialogProvider>
        <Toaster position="top-right" />
      </body>
    </html>
  );
}
