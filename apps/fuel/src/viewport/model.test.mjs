import test from "node:test";
import assert from "node:assert/strict";
import { intervalLabel, productRows, rankedRegions } from "./model.ts";

const rows = [
  {
    region_key: "a",
    label: "서울",
    product_code: "B027",
    station_count: 3,
    average_price: 1800,
  },
  {
    region_key: "b",
    label: "경기",
    product_code: "B027",
    station_count: 1,
    average_price: 1750,
  },
  {
    region_key: "a",
    label: "서울",
    product_code: "D047",
    station_count: 4,
    average_price: 1650,
  },
  {
    region_key: "c",
    label: "부산",
    product_code: "B027",
    station_count: 0,
    average_price: 0,
  },
];

test("선택 유종이 없으면 전체, 중복 선택은 한 번만 표시", () => {
  assert.deepEqual(productRows(rows, []), rows);
  assert.deepEqual(productRows(rows, ["D047", "D047"]), [rows[2]]);
  assert.deepEqual(productRows(rows, ["K015"]), []);
});

test("지역 평균은 동일 유종의 표본이 있는 곳만 오름차순으로 정렬하고 원본을 보존", () => {
  const before = structuredClone(rows);
  assert.deepEqual(rankedRegions(rows, "B027"), [rows[1], rows[0]]);
  assert.deepEqual(rows, before);
});

test("마지막 구간은 실제 최고가를 포함하고 중간 구간은 상한을 제외", () => {
  const bin = { start: 1700, end: 1720 };
  assert.equal(intervalLabel(bin, false, 1800), "1,700원 ~ 1,720원 미만");
  assert.equal(intervalLabel(bin, true, 1719), "1,700원 ~ 1,719원 이하");
});
