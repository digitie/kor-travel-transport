import { it, expect } from "vitest";
import {
  parseLink,
  preferences,
  placesPath,
  defaultCamera,
  keepWords,
} from "./model";
const site = "https://fuel.digitie.mywire.org";
it("resolves station coordinates and selected grade", () => {
  expect(
    parseLink(site + "/?station=101&latitude=37.4&longitude=127&product=D047"),
  ).toEqual({
    kind: "station",
    product: "D047",
    station: { id: 101, coordinate: [127, 37.4] },
  });
});
it("accepts canonical web views", () => {
  for (const path of ["/", "/public/fuel"])
    expect(parseLink(site + path)?.kind).toBe("map");
  for (const path of ["/statistics", "/public/fuel/statistics"])
    expect(parseLink(site + path)?.kind).toBe("stats");
});
it("rejects invalid station and unrelated URLs", () => {
  for (const url of [
    site + ".example.org/",
    site + "/api",
    site + "/?station=2",
    site + "/?station=0&latitude=37&longitude=126",
    site + "/?station=1&latitude=52&longitude=126",
    "http://fuel.digitie.mywire.org/",
    "broken",
  ])
    expect(parseLink(url)).toBeNull();
});
it("restores only known products and requests price and region data", () => {
  const p = preferences(
    JSON.stringify({ products: ["B027", "oops", "B027"], sorted: false }),
  );
  expect(p.products).toEqual(["B027"]);
  expect(p.sorted).toBe(false);
  expect(preferences("{").sorted).toBe(true);
  expect(p.picked).toBe(true);
  expect(preferences(null).picked).toBe(false);
  expect(preferences('{"products":[],"picked":true}').picked).toBe(true);
  const path = placesPath(defaultCamera, p.products, p.filters);
  for (const param of [
    "product_codes=B027",
    "include_fuel_statistics=true",
    "include_viewport_sigungu=true",
  ])
    expect(path).toContain(param);
});
it("starts in Suji when the device cannot locate the user", () => {
  expect(defaultCamera.center).toEqual([127.0977, 37.322]);
  expect(placesPath(defaultCamera, [], preferences(null).filters)).toContain(
    "center_lon=127.09770",
  );
});
import { visibleRanked, rankingArea, retryRead } from "./model";
it("keeps the same nearby request when collapsing the list within 5 km", () => {
  const folded = {
    ...defaultCamera,
    bounds: { ...defaultCamera.bounds, north: 37.36 },
  };
  expect(rankingArea(folded, "radius_5km")).toEqual(
    rankingArea(defaultCamera, "radius_5km"),
  );
  expect(rankingArea(folded, "viewport")).not.toEqual(
    rankingArea(defaultCamera, "viewport"),
  );
});
it("only previews ranked stations inside the map", () => {
  const station = {
    station_key: "11",
    name: "수지",
    latitude: 37.32,
    longitude: 127.098,
    address: null,
    price: 1700,
    distance_m: 200,
  };
  expect(
    visibleRanked(
      [
        station,
        { ...station, longitude: 127.4 },
        { ...station, station_key: "oops" },
      ],
      defaultCamera,
    ),
  ).toEqual([station]);
});
it("retries temporary outages with a limit", () => {
  expect(retryRead(1, { status: 502 })).toBe(true);
  expect(retryRead(3, { status: 502 })).toBe(false);
  expect(retryRead(0, { status: 429 })).toBe(false);
});

import { overlapping, readDelay } from "./model";
it("honors provider backoff and caps overload retries", () => {
  expect(readDelay(0, { retryAfter: 60 })).toBeGreaterThanOrEqual(60000);
  expect(retryRead(1, { status: 503 })).toBe(false);
});
it("keeps overlapping ranked and last known markers selectable", () => {
  const points = [
    { name: "가", id: 1, coordinate: [127, 37] as [number, number] },
    { name: "나", id: 2, coordinate: [127.00001, 37] as [number, number] },
  ];
  expect(overlapping(points, [127, 37], 14)).toEqual(points);
});
it("joins letters inside a word and leaves spaces breakable", () => {
  const text = "바로 찾을 수 있습니다.";
  const joined = keepWords(text);
  expect(joined.split(" ")).toHaveLength(4);
  expect(joined.split(" ")[0]).toBe("바\u2060로");
  expect(joined.replaceAll("\u2060", "")).toBe(text);
});
