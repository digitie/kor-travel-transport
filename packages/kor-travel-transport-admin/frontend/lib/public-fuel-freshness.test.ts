import { expect, it } from "vitest";

import { publicFuelPricesStale } from "./public-fuel-freshness";

const refreshed = "2026-12-23T00:00:00Z";
const at = (generated_at: string, fuel_prices_stale = true) =>
  publicFuelPricesStale({ fuel_prices_stale, fuel_prices_last_refreshed_at: refreshed, generated_at });

it("마지막 시도가 실패해도 마지막 성공 뒤 24시간까지는 오래됐다고 하지 않는다", () => {
  expect(at("2026-12-23T08:01:00Z")).toBe(false);
  expect(at("2026-12-24T00:00:00Z")).toBe(false);
  expect(at("2026-12-24T00:00:01Z")).toBe(true);
});

it("서버가 최신이라고 하면 그대로 따르고, 판정이 없으면 모른다고 한다", () => {
  expect(at("2026-12-30T00:00:00Z", false)).toBe(false);
  expect(publicFuelPricesStale({ fuel_prices_last_refreshed_at: refreshed })).toBeNull();
});

it("마지막 성공 시각을 모르면 서버 판정을 따르고, 응답 시각이 없으면 지금과 견준다", () => {
  expect(publicFuelPricesStale({ fuel_prices_stale: true })).toBe(true);
  expect(publicFuelPricesStale({ fuel_prices_stale: true, fuel_prices_last_refreshed_at: null })).toBe(true);
  expect(publicFuelPricesStale({ fuel_prices_stale: true, fuel_prices_last_refreshed_at: "2020-01-01T00:00:00Z" })).toBe(true);
  expect(publicFuelPricesStale({ fuel_prices_stale: true, fuel_prices_last_refreshed_at: new Date().toISOString() })).toBe(false);
});
