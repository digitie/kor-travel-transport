// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterAll, afterEach, expect, it, vi } from "vitest";
import { NearbyFuelMap } from "./nearby-fuel-map";

const map = vi.hoisted(() => {
  vi.stubEnv("NEXT_PUBLIC_VWORLD_API_KEY", "test-key");
  return { fitBounds: vi.fn(), handlers: new Map<string, () => void>() };
});

// Exercise the actual VWorld React components with a DOM marker host in place of WebGL.
vi.mock("maplibre-gl", () => ({
  setWorkerUrl: vi.fn(), addProtocol: vi.fn(), ScaleControl: class {}, NavigationControl: class {},
  Map: class {
    constructor(private options: { container: HTMLElement }) {}
    getContainer() { return this.options.container; }
    getZoom() { return 14; }
    getMaxZoom() { return 19; }
    fitBounds = map.fitBounds;
    on(type: string, fn: () => void) { map.handlers.set(type, fn); }
    off(type: string) { map.handlers.delete(type); }
    addControl() {}
    removeControl() {}
    setTransformRequest() {}
    setMinZoom() {}
    setMaxZoom() {}
    setMaxBounds() {}
    remove() {}
  },
  Marker: class {
    constructor(private options: { element: HTMLElement }) {}
    getElement() { return this.options.element; }
    setLngLat(coords: number[]) { this.getElement().dataset.coordinates = coords.join(","); return this; }
    setOffset() { return this; }
    addTo(target: { getContainer(): HTMLElement }) { target.getContainer().append(this.getElement()); return this; }
    remove() { this.getElement().remove(); }
  },
}));

afterEach(() => { cleanup(); vi.clearAllMocks(); });
afterAll(() => vi.unstubAllEnvs());

it("fits the origin and ranked stations, and keeps the parent selection in sync without moving the camera", () => {
  const origin: [number, number] = [127, 37];
  const stations = [
    { station_key: "24", name: "서쪽 주유소", longitude: 126.5, latitude: 37.2, price: 1650 },
    { station_key: "B9", name: "북쪽 주유소", longitude: 126.8, latitude: 37.5, price: 1690 },
  ];
  const onSelect = vi.fn();
  const props = { origin, stations, onSelect };
  const view = render(<NearbyFuelMap {...props} selectedId={null} />);
  act(() => map.handlers.get("load")?.());

  expect(screen.getByRole("img", { name: "내 위치" }).dataset.coordinates).toBe("127,37");
  const first = screen.getByRole("button", { name: "1위 서쪽 주유소, 1,650원" });
  const second = screen.getByRole("button", { name: "2위 북쪽 주유소, 1,690원" });
  expect(first.dataset.coordinates).toBe("126.5,37.2");
  expect(second.textContent).toContain("2위1,690원");
  expect(map.fitBounds).toHaveBeenCalledWith([[126.49, 36.99], [127.01, 37.51]], expect.any(Object));

  fireEvent.click(second);
  expect(onSelect).toHaveBeenCalledWith("B9");
  expect(second.getAttribute("aria-pressed")).toBe("false");
  view.rerender(<NearbyFuelMap {...props} stations={[...stations]} selectedId="B9" />);
  expect(second.getAttribute("aria-pressed")).toBe("true");
  expect(Number(second.style.zIndex)).toBeGreaterThan(Number(first.style.zIndex));
  view.rerender(<NearbyFuelMap {...props} selectedId="24" />);
  expect(first.getAttribute("aria-pressed")).toBe("true");
  expect(second.getAttribute("aria-pressed")).toBe("false");
  expect(map.fitBounds).toHaveBeenCalledTimes(1);

  view.rerender(<NearbyFuelMap {...props} origin={[128, 36]} stations={[]} selectedId={null} />);
  expect(screen.getByRole("img", { name: "내 위치" }).dataset.coordinates).toBe("128,36");
  expect(screen.queryByRole("button")).toBeNull();
  expect(map.fitBounds).toHaveBeenLastCalledWith([[127.99, 35.99], [128.01, 36.01]], expect.any(Object));
});
