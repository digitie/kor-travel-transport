"use client";

import type { ReactNode } from "react";
import { InfoBackDismiss } from "@/lib/info-back-dismiss";

/** 공개 유가 화면 안의 안내 풍선을 휴대폰의 뒤로 가기로 닫는다. */
export function PublicBackDismiss({ children }: { children: ReactNode }) {
  return <InfoBackDismiss value>{children}</InfoBackDismiss>;
}
