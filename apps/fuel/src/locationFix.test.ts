import { it, expect } from "vitest";
import { localFix } from "./locationFix";
const fix = {
  timestamp: 100000,
  coords: { longitude: 127.079, latitude: 37.314, accuracy: 12 },
};
it("accepts a delayed fresh fix after the loading indicator timed out", () => {
  expect(localFix(fix, 120000)).toEqual([127.079, 37.314]);
});
it("requires a recent accurate cached position", () => {
  expect(localFix(fix, 150000, true)).toBeDefined();
  expect(localFix(fix, 161000, true)).toBeUndefined();
  expect(
    localFix(
      { ...fix, coords: { ...fix.coords, accuracy: 3000 } },
      100001,
      true,
    ),
  ).toBeUndefined();
});
it("rejects unavailable or out-of-region positions", () => {
  expect(localFix(null, 100000)).toBeUndefined();
  expect(
    localFix({ ...fix, coords: { ...fix.coords, longitude: 0 } }, 100000),
  ).toBeUndefined();
});
