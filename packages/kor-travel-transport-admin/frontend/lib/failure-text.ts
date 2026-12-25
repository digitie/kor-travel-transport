// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Youn-sok Choi (digitie)
import { withRequestId } from "@kor-travel/ui/request-id";

/** 화면에 보일 실패 문구. 한글 문구가 없는 오류(연결 끊김 등)는 `fallback`을 쓰고, 요청 번호가 있으면 끝에 붙인다. `ErrorText`가 나눠 그린다. */
export function failureText(reason: unknown, fallback: string, next = ""): string {
  const message = reason instanceof Error && /[가-힣]/.test(reason.message) ? reason.message : fallback;
  const id = reason instanceof Error && "requestId" in reason && typeof reason.requestId === "string" ? reason.requestId : null;
  return withRequestId(message + next, id);
}
