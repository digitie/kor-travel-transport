// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { EvItem } from "@/lib/public-ev";
import { PublicEv } from "./public-ev";

// 지도와 네트워크만 대체하고 충전소 선택·주소·상세 시트는 실제 화면을 쓴다.
vi.mock("next/dynamic", () => ({
  default: () => function MapButtons({ onSelect }: { onSelect: (item: EvItem) => void }) {
    return ["A", "B"].map(id => <button key={id} type="button" onClick={() => onSelect({
      station_id: id, name: id + " 충전소", address: null, longitude: 127, latitude: 37,
      speed: null, max_kw: null, available: 0, total: 1,
    })}>{id}</button>);
  },
}));
vi.mock("@/lib/use-public-ev", () => ({
  useNow: () => 0,
  usePublicEv: () => ({ data: null, fresh: false, late: false }),
}));

afterEach(() => {
  cleanup();
  window.history.replaceState(null, "", "/");
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it("A를 아래로 밀고 닫히기 전에 B를 선택하면 B의 상세와 주소가 유지된다", () => {
  vi.useFakeTimers();
  vi.stubGlobal("matchMedia", () => Object.assign(new EventTarget(), { matches: false }));
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  render(<PublicEv />);
  fireEvent.click(screen.getByRole("button", { name: "A" }));
  const sheet = screen.getByRole("dialog", { name: "A 충전소" });
  fireEvent.touchStart(sheet, { touches: [{ clientX: 0, clientY: 0 }] });
  fireEvent.touchMove(sheet, { touches: [{ clientX: 0, clientY: 160 }] });
  fireEvent.touchEnd(sheet);
  expect(sheet.style.transform).toBe("translateY(100%)");
  act(() => vi.advanceTimersByTime(100));
  fireEvent.click(screen.getByRole("button", { name: "B" }));
  act(() => vi.advanceTimersByTime(200));
  expect(screen.getByRole("dialog", { name: "B 충전소" })).toBe(sheet);
  expect(sheet.style.transform).toBe("");
  expect(window.location.search).toBe("?station=B");
});
