// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { StationAddressActions } from "./station-address-actions";

const station = { name: "시험 주유소", address: " 서울 시험로 10 ", latitude: 37.5, longitude: 127 };
const shareAddress = () => fireEvent.click(screen.getByRole("button", { name: "주소 공유" }));
const copyAddress = () => fireEvent.click(screen.getByRole("button", { name: "주소 복사" }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("공유창과 클립보드에 받는 앱이 사용할 주소를 보낸다", async () => {
  const share = vi.fn().mockResolvedValue(undefined), writeText = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { share, clipboard: { writeText } });
  render(<StationAddressActions station={station} />);
  shareAddress();
  await screen.findByText("주소를 공유했습니다.");
  expect(share).toHaveBeenCalledWith({ title: station.name, text: "서울 시험로 10" });
  copyAddress();
  await screen.findByText("주소를 복사했습니다.");
  expect(writeText).toHaveBeenCalledWith("서울 시험로 10");
});

it("공유 취소는 클립보드를 변경하지 않고 다음 공유 실패를 구분한다", async () => {
  const share = vi.fn().mockRejectedValueOnce(new DOMException("cancel", "AbortError")).mockRejectedValueOnce(new Error("denied"));
  const writeText = vi.fn();
  vi.stubGlobal("navigator", { share, clipboard: { writeText } });
  render(<StationAddressActions station={station} />);
  shareAddress();
  await screen.findByText("공유를 취소했습니다.");
  shareAddress();
  await screen.findByText(/공유창을 열지 못했습니다/);
  expect(writeText).not.toHaveBeenCalled();
});

it.each([
  {},
  { share: vi.fn(), canShare: () => false, clipboard: { writeText: vi.fn().mockRejectedValue(new Error("denied")) } },
])("공유나 자동 복사가 불가능하면 주소를 직접 선택하게 한다", async (browser) => {
  vi.stubGlobal("navigator", browser);
  const { rerender } = render(<StationAddressActions station={station} />);
  shareAddress();
  await screen.findByText(/주소 공유를 지원하지 않습니다/);
  copyAddress();
  const input = await screen.findByRole<HTMLInputElement>("textbox", { name: "복사할 주유소 주소" });
  expect(document.activeElement).toBe(input);
  expect(input.value).toBe("서울 시험로 10");
  expect([input.selectionStart, input.selectionEnd]).toEqual([0, input.value.length]);
  rerender(<StationAddressActions station={{ name: "다른 지점", address: "부산 시험길 2" }} />);
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByText(/선택해서 복사/)).toBeNull();
});

it.each([undefined, null, " "])("주소가 없어도 저장된 좌표로 길을 찾는다", (address) => {
  render(<StationAddressActions station={{ ...station, address }} />);
  expect(screen.getByText("주소 미제공")).toBeTruthy();
  for (const name of ["주소 공유", "주소 복사"]) {
    expect(screen.getByRole<HTMLButtonElement>("button", { name }).disabled).toBe(true);
  }
  fireEvent.click(screen.getByText("길찾기"));
  const url = new URL(screen.getByRole<HTMLAnchorElement>("link", { name: "Google 지도" }).href);
  expect(url.searchParams.get("destination")).toBe("37.5,127");
});

it("좌표가 없으면 장소 검색 링크를 제공한다", () => {
  render(<StationAddressActions station={{ name: station.name, address: "서울 시험로 10" }} />);
  fireEvent.click(screen.getByText("길찾기"));
  const url = new URL(screen.getByRole<HTMLAnchorElement>("link", { name: "Google 지도 검색" }).href);
  expect(url.searchParams.get("query")).toBe("시험 주유소 서울 시험로 10");
});

it("마이현대는 요청한 화면에서만 장소 링크를 공유창에 보낸다", async () => {
  const share = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { share });
  const { rerender } = render(<StationAddressActions station={station} />);
  fireEvent.click(screen.getByText("길찾기"));
  expect(screen.queryByRole("button", { name: "마이현대" })).toBeNull();
  rerender(<StationAddressActions station={station} myHyundai />);
  fireEvent.click(screen.getByRole("button", { name: "마이현대" }));
  await screen.findByText("공유창에 위치를 전달했습니다.");
  expect(share).toHaveBeenCalledWith(expect.objectContaining({ title: station.name, url: expect.stringContaining("https://map.kakao.com/link/map/") }));
});
