// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Youn-sok Choi (digitie)
// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { Place } from "@/lib/journey";
import { BusRouteSummary, EndpointActions, RailMapLabel, TransitHeading, transitMode } from "./transit-map-ui";

afterEach(cleanup);

const station: Place = {
  id: 1, name: "서울역", kind: "rail_station", source: "kric_station_codes", subtitle: "서울교통공사",
  line_names: ["1호선", "4호선", "공항철도", "경의중앙선"], longitude: 126.97, latitude: 37.55,
  prices: [], facilities: [], updated_at: "2026-12-30T03:00:00Z",
};

it("환승역은 두 노선과 나머지 개수를 표시하고 노선이 없는 일반철도에는 가짜 노선을 붙이지 않는다", () => {
  const { container, rerender } = render(<RailMapLabel place={station} />);
  expect(container.querySelector(".rail-map-label")?.getAttribute("data-mode")).toBe("metro");
  expect(container.querySelector(".rail-map-name")?.textContent).toBe(station.name);
  expect(container.querySelectorAll(".rail-line-badge")).toHaveLength(2);
  expect(container.textContent).toContain("+2");
  rerender(<RailMapLabel place={{ ...station, source: "korail_public_guide", line_names: [] }} />);
  expect(container.querySelector(".rail-map-label")?.getAttribute("data-mode")).toBe("rail");
  expect(container.querySelector(".rail-map-lines")).toBeNull();
});

it("지도 제목의 구분 정보와 항구의 동명 구분을 유지하고 다른 장소에는 적용하지 않는다", () => {
  const { rerender } = render(<TransitHeading place={station} title={<>서울역 <small>서울교통공사</small></>} />);
  expect(screen.getByRole("heading", { name: "서울역 서울교통공사" })).toBeTruthy();
  rerender(<TransitHeading place={{ ...station, kind: "ferry_port" }} title="시험항 · P01 · 지역 미확인" />);
  expect(screen.getByRole("heading", { name: "시험항 · P01 · 지역 미확인" })).toBeTruthy();
  expect(transitMode({ ...station, kind: "airport" })).toBeNull();
});

it("출발·도착 동작은 각 한 번만 전달하고 지정할 수 없는 철도역은 두 동작을 막는다", () => {
  const actions = { onDeparture: vi.fn(), onArrival: vi.fn() };
  const { rerender } = render(<EndpointActions {...actions} />);
  fireEvent.click(screen.getByRole("button", { name: "출발지로 선택" }));
  expect(actions.onArrival).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "도착지로 선택" }));
  rerender(<EndpointActions {...actions} changeDeparture changeArrival />);
  expect(screen.getByRole("button", { name: "출발지 변경" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "도착지 변경" })).toBeTruthy();
  rerender(<EndpointActions {...actions} rail disabled />);
  for (const name of ["출발로 지정", "도착으로 지정"]) {
    expect((screen.getByRole("button", { name }) as HTMLButtonElement).disabled).toBe(true);
  }
  expect(actions.onDeparture).toHaveBeenCalledTimes(1);
  expect(actions.onArrival).toHaveBeenCalledTimes(1);
});

it("선택한 터미널이 바뀌면 경로와 운행일도 바뀐다", () => {
  const { rerender } = render(<BusRouteSummary departure="서울" date="2026-12-30" />);
  expect(screen.getByText("미선택")).toBeTruthy();
  rerender(<BusRouteSummary departure="부산" arrival="서울" date="2026-12-31" />);
  expect(screen.getAllByRole("definition").map(node => node.textContent)).toEqual(["부산", "서울"]);
  expect(screen.getByRole("link", { name: "2026-12-31 시간표 보기" }).getAttribute("href")).toBe("#bus-departures");
});
