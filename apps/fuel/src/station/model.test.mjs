import { test } from "node:test";
import assert from "node:assert/strict";
import { gradeFor, phoneUri, trendPath } from "./model.ts";

const row = {
  scope: "sigungu",
  grade: "A",
  grade_label: "저렴",
  price: 1700,
  difference: -40,
};
const data = {
  product_code: "B027",
  station: { station_id: 7, comparisons: [row] },
};
test("현재 지점, 유종, 시군구와 가격이 모두 일치할 때만 등급 표시", () => {
  assert.equal(gradeFor(data, 7, "B027", 1700), row);
  assert.equal(gradeFor(data, 6, "B027", 1700), undefined);
  assert.equal(gradeFor(data, 7, "D047", 1700), undefined);
  assert.equal(gradeFor(data, 7, "B027", 1701), undefined);
  const nationwide = { ...row, scope: "nationwide", product_code: "D047" };
  const station = { ...data.station, product_grades: [nationwide] };
  assert.equal(gradeFor({ ...data, station }, 7, "D047", 1700), undefined);
  const diesel = { ...row, product_code: "D047" };
  assert.equal(
    gradeFor(
      { ...data, station: { ...station, product_grades: [diesel] } },
      7,
      "D047",
      1700,
    ),
    diesel,
  );
});
test("한국 날짜 기준으로 월 경계는 연결하고 빈 날은 끊음", () => {
  const points = ["2026-11-30", "2026-12-01", "2026-12-03"].map(
    (day, instant) => ({
      day,
      instant,
      price: 1500,
    }),
  );
  assert.equal(
    trendPath(
      points,
      (t) => t,
      (p) => p - 1490,
    ),
    "M0.00 10.00h0.01L1.00 10.00M2.00 10.00h0.01",
  );
  assert.equal(trendPath([], Number, Number), "");
});
test("전화번호 형식만 다이얼러에 전달", () => {
  assert.equal(phoneUri("(02) 1234-5678"), "tel:0212345678");
  assert.equal(phoneUri("+82 2-1234-5678"), "tel:+82212345678");
  for (const text of ["", "*123#", "tel:12", "010-1234-1234;4"])
    assert.equal(phoneUri(text), null);
});
