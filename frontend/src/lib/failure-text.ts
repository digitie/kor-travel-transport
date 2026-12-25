// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Youn-sok Choi (digitie)
import { withRequestId } from "@kor-travel/ui/request-id";

/** 화면에 보일 실패 문구. 한글 문구가 없는 오류(연결 끊김 등)는 `fallback`을 쓴다. 요청 번호가 있으면 끝에 붙이고 `ErrorText`가 나눠 그린다. */
export function failureText(reason: unknown, fallback: string): string {
  if (!(reason instanceof Error)) return fallback;
  return withRequestId(/[가-힣]/.test(reason.message) ? reason.message : fallback, "requestId" in reason && typeof reason.requestId === "string" ? reason.requestId : null);
}
