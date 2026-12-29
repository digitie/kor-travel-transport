import test from "node:test";
import assert from "node:assert/strict";
import { parseCatalog, toRegion, toggleProduct } from "./model.ts";
import { fuelRegionDefault } from "../../../../packages/kor-travel-transport-admin/frontend/lib/public-fuel-region.ts";
import { FUEL_CHART_ORDER } from "../../../../packages/kor-travel-transport-admin/frontend/lib/fuel-chart-model.ts";

const area = {
  sigungu_value: "A",
  sigungu_name: "가구",
  station_count: 5,
  bounds: [126, 35, 128, 37],
};
const row = { sido_value: "01", sido_name: "테스트시", sigungu: [area] };

test("유종을 선택한 순서와 무관하게 웹 순서를 유지하고 마지막 해제 시 전체로 돌아간다", () => {
  const selected = toggleProduct(FUEL_CHART_ORDER, ["K015"], "B027");
  assert.deepEqual(selected, ["B027", "K015"]);
  assert.deepEqual(toggleProduct(FUEL_CHART_ORDER, ["B027"], "B027"), []);
});

test("선택한 시군구의 경계 조회 키와 지도 범위를 보존한다", () => {
  const catalog = parseCatalog({ items: [row] });
  const province = catalog.items[0];
  assert.deepEqual(toRegion(province, province.sigungu[0]), {
    name: "테스트시 가구",
    label: "테스트시 가구",
    sido_value: "01",
    sigungu_value: "A",
    bounds: { west: 126, south: 35, east: 128, north: 37 },
  });
});

test("현재 시군구가 지도 중심보다 우선하며 누락 시 중심의 좁은 지역으로 돌아간다", () => {
  const smaller = {
    ...area,
    sigungu_value: "B",
    bounds: [126.5, 35.5, 127.5, 36.5],
  };
  const catalog = parseCatalog({
    items: [{ ...row, sigungu: [area, smaller] }],
  });
  const current = { sido_value: "01", sigungu_value: "A" };
  assert.deepEqual(fuelRegionDefault(catalog, current, [127, 36]), current);
  assert.equal(
    fuelRegionDefault(catalog, undefined, [127, 36]).sigungu_value,
    "B",
  );
});

test("빈 목록과 잘못된 범위는 재시도 대상으로 처리한다", () => {
  assert.throws(() => parseCatalog({ items: [] }));
  for (const bounds of [
    [126, 35, 128],
    [128, 35, 126, 37],
    [126, NaN, 128, 37],
  ]) {
    assert.throws(() =>
      parseCatalog({ items: [{ ...row, sigungu: [{ ...area, bounds }] }] }),
    );
  }
});
