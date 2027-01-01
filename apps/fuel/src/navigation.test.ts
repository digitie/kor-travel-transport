import { describe, expect, it } from "vitest";
import type { Camera, StationRef } from "./model";
import {
  closeLayer,
  leaveSpot,
  openLayer,
  returnToSpot,
  type Layer,
  type Nav,
} from "./navigation";

const empty: Nav = { layers: [], trail: [] };
const at = (x: number, zoom = 12): Camera => ({
  center: [x, 37],
  zoom,
  bounds: { west: x - 1, east: x + 1, south: 36, north: 38 },
});
const station = (id: number): StationRef => ({ id, coordinate: [127, 37] });
const detail = (id: number): Layer => ({
  page: "station",
  station: station(id),
});

describe("뒤로 가기", () => {
  it("겹친 주유소 목록에서 연 상세를 닫으면 목록으로 돌아간다", () => {
    const list: Layer = { page: "overlap", near: [station(1), station(2)] };
    const open = openLayer(openLayer(empty, list), detail(1));
    const nav = closeLayer(open, open.layers[1]);
    expect(nav.layers).toEqual([list]);
    expect(closeLayer(nav, list).layers).toEqual([]);
  });

  it("같은 창을 두 번 열거나 닫아도 다른 창에 영향을 주지 않는다", () => {
    const once = openLayer(openLayer(empty, { page: "area" }), detail(1));
    expect(openLayer(once, detail(1))).toBe(once);
    expect(openLayer(once, detail(2)).layers).toHaveLength(3);
    const closed = closeLayer(once, once.layers[1]);
    expect(closeLayer(closed, once.layers[1])).toBe(closed);
  });

  it("지도를 옮길 때마다 직전 자리와 열려 있던 창으로 차례대로 돌아간다", () => {
    let nav = leaveSpot(empty, at(127));
    nav = leaveSpot(openLayer(nav, detail(3)), at(128, 16));
    expect(nav.layers).toEqual([]);
    const second = returnToSpot(nav)!;
    expect(second.spot).toMatchObject({ center: [128, 37], zoom: 16 });
    expect(second.nav.layers).toEqual([detail(3)]);
    const first = returnToSpot({ ...second.nav, layers: [] })!;
    expect(first.spot.center).toEqual([127, 37]);
    expect(first.nav).toEqual(empty);
    expect(returnToSpot(first.nav)).toBeUndefined();
  });

  it("움직이지 않은 자리는 다시 남기지 않고 기록은 20곳까지만 둔다", () => {
    const nav = leaveSpot(empty, at(127));
    expect(leaveSpot(nav, at(127))).toBe(nav);
    let many = empty;
    for (let i = 0; i < 30; i++) many = leaveSpot(many, at(125 + i / 10));
    expect(many.trail).toHaveLength(20);
    expect(many.trail.at(-1)!.center[0]).toBeCloseTo(127.9);
  });
});
