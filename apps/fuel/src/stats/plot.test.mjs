import test from "node:test";
import assert from "node:assert/strict";
import { difference, nearest, plot } from "./plot.ts";
const s = (day, value) => ({
  day: "2026-01-" + String(day).padStart(2, "0"),
  value,
});

test("누락일과 미제공 가격에서 선을 끊고 실제 날짜 간격을 유지한다", () => {
  const {
    lines: [runs],
  } = plot([[s(1, 1), s(2, 2), s(4, 3), s(5, null), s(6, 4)]], 100, 100, 1);
  assert.deepEqual(
    runs.map((r) => r.length),
    [2, 1, 1],
  );
  assert.equal(runs[1][0].x, 60);
  assert.equal(nearest(runs.flat(), 90), 4);
});
test("주간 비교선은 같은 날짜·가격 축을 공유한다", () => {
  const {
    lines: [a, b],
  } = plot(
    [
      [s(1, 1500), s(8, 1510)],
      [s(8, 1510), s(22, 1520)],
    ],
    210,
    100,
    7,
  );
  assert.equal(a.length, 1);
  assert.equal(b.length, 2);
  assert.equal(a[0][1].x, b[0][0].x);
  assert.equal(a[0][1].y, b[0][0].y);
  assert.equal(difference(1500.11, 1501.23), -1.12);
});
test("단일 기록과 빈 목록", () => {
  assert.equal(plot([[s(1, null)]], 100, 100, 1), null);
  assert.equal(plot([[s(1, 1300)]], 100, 100, 1).lines[0][0][0].x, 50);
});
