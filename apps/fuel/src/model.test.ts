import { it, expect } from "vitest";
import { parseLink, preferences, placesPath, defaultCamera } from "./model";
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
