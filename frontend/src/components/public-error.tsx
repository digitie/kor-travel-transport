"use client";

import { createAppErrorPanel } from "@kor-travel/ui/app-error-panel";
import { useErrorRecovery } from "@kor-travel/ui/error-recovery";
import { RefreshCw } from "lucide-react";

import { Button } from "@/components/ui/button";
import { errorRecovery } from "@/lib/error-recovery";

/** 화면을 그리다 실패했을 때. 누구나 보는 화면이라 오류 내용은 보이지 않는다. */
export const PublicError = createAppErrorPanel({
  Button,
  useRecovery: (error, reset) => useErrorRecovery(error, reset, errorRecovery),
  render: ({ retry, standalone }) => (
    <section role="alert" className={`mx-auto flex max-w-md flex-col items-start justify-center gap-3 px-6 py-10 ${standalone ? "min-h-dvh" : "min-h-80"}`}>
      <h1 className="m-0 text-lg font-semibold">화면을 표시하지 못했습니다</h1>
      <p className="m-0 text-sm text-muted-foreground">다시 시도해 주세요. 계속 같은 화면이 보이면 잠시 뒤에 다시 열어 주세요.</p>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="button" size="lg" className="min-h-11" onClick={retry}>
          <RefreshCw data-icon="inline-start" aria-hidden="true" />
          다시 시도
        </Button>
        {/* 화면 상태를 버리고 처음부터 연다. */}
        {/* eslint-disable-next-line @next/next/no-html-link-for-pages */}
        <a className="inline-flex min-h-11 items-center px-3 text-sm font-medium underline underline-offset-4" href="/">첫 화면으로</a>
      </div>
    </section>
  ),
});
