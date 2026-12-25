"use client";

import "./globals.css";
import { PublicError } from "@/components/public-error";

export default function GlobalError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <html lang="ko">
      <body>
        <title>공항 주차 현황</title>
        <PublicError error={error} reset={reset} standalone />
      </body>
    </html>
  );
}
