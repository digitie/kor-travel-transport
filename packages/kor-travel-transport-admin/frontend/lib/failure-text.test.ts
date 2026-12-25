// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Youn-sok Choi (digitie)
import { splitRequestId } from "@kor-travel/ui/request-id";
import { expect, test } from "vitest";
import { failureNote, failureText } from "./failure-text";
import { TransportError } from "./journey";

test("서버의 한글 문구에 다음 할 일과 요청 번호를 붙인다", () => {
  const text = failureText(new TransportError("저장하지 못했습니다.", 500, 0, undefined, "req-1"), "실패", " 다시 저장하세요.");
  expect(splitRequestId(text)).toEqual({ message: "저장하지 못했습니다. 다시 저장하세요.", requestId: "req-1" });
});

test.each([new TypeError("Failed to fetch"), "끊김", undefined])("한글 문구가 없는 실패는 정해 둔 문구를 쓴다", (reason) => {
  expect(failureText(reason, "불러오지 못했습니다.")).toBe("불러오지 못했습니다.");
});

test("화면이 정한 문구는 그대로 두고 요청 번호만 붙인다", () => {
  const reason = new TransportError("정보를 불러오지 못했습니다.", 500, 0, undefined, "req-2");
  expect(splitRequestId(failureNote("시간표를 불러오지 못했습니다.", reason))).toEqual({ message: "시간표를 불러오지 못했습니다.", requestId: "req-2" });
  expect(failureNote("시간표를 불러오지 못했습니다.", new TypeError("Failed to fetch"))).toBe("시간표를 불러오지 못했습니다.");
});
