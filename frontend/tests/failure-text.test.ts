// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Youn-sok Choi (digitie)
import { splitRequestId } from "@kor-travel/ui/request-id";
import { expect, test } from "vitest";
import { ApiError } from "@/lib/api";
import { failureText } from "@/lib/failure-text";

test("서버가 매긴 요청 번호를 문구와 함께 보인다", () => {
  expect(splitRequestId(failureText(new ApiError("요금을 계산하지 못했습니다.", 500, "req-1"), "실패")))
    .toEqual({ message: "요금을 계산하지 못했습니다.", requestId: "req-1" });
  expect(failureText(new Error("연결이 끊겼습니다."), "실패")).toBe("연결이 끊겼습니다.");
  expect(failureText("끊김", "실패")).toBe("실패");
});
