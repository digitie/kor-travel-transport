// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Youn-sok Choi (digitie)
import { withRequestId } from "@kor-travel/ui/request-id";

/** 화면에 보일 실패 문구. 요청 번호가 있으면 끝에 붙이고 `ErrorText`가 나눠 그린다. */
export function failureText(reason: unknown, fallback: string): string {
  if (!(reason instanceof Error)) return fallback;
  return withRequestId(reason.message, "requestId" in reason && typeof reason.requestId === "string" ? reason.requestId : null);
}
