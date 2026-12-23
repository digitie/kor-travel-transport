// @vitest-environment jsdom
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { TransportReferenceList } from "./transport-reference-list";

// 배가 있는데 좌표가 없는 항구를 많은 순서로 보고 그 자리에서 좌표를 넣는다.
vi.mock("@/lib/journey-hooks", () => ({ useSeoulToday: () => "2026-12-23" }));
vi.mock("next/dynamic", () => ({ default: () => function MapFixture({ listContent, details }: { listContent?: ReactNode; details?: ReactNode }) {
  return <div>{listContent}<aside>{details}</aside></div>;
} }));
vi.mock("./journey-controls", () => ({
  PlaceDetails: () => null, FerryDepartures: () => null,
  MultiSearch: ({ options, onInspect }: { options: { id: string; name: string; description: string }[]; onInspect: (id: string) => void }) =>
    <ul>{options.map((option) => <li key={option.id}><button type="button" onClick={() => onInspect(option.id)}>{option.name}</button>{option.description}</li>)}</ul>,
}));
vi.mock("./rail-timetables", () => ({ RailTimetables: () => null }));

const port = (id: number, name: string, extra: object) => ({ id, kind: "ferry_port", source: "data_go_kr_maritime", provider_id: `SEA${id}`, name,
  longitude: null, latitude: null, line_names: [], facilities: [], prices: [], updated_at: "2026-12-23T00:00:00Z", ...extra });
let root: Root, host: HTMLDivElement, fetchMock: ReturnType<typeof vi.fn>;
const names = () => [...host.querySelectorAll("li button")].map((button) => button.textContent);
const click = (text: string) => act(async () => { [...host.querySelectorAll<HTMLButtonElement>("button")].find((button) => button.textContent?.startsWith(text))!.click(); });
const type = (selector: string, value: string) => act(async () => {
  const input = host.querySelector<HTMLInputElement>(selector)!;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
});

beforeEach(async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  fetchMock = vi.fn(async (url: string) => new Response(JSON.stringify(url.includes("place-locations")
    ? { location_source: "admin_manual", manual_location_revision: "r1" }
    : { items: [port(1, "적은 곳", { location_needed: true, daily_departures: 2 }), port(2, "외국", { location_needed: false, daily_departures: 9 }),
      port(3, "많은 곳", { location_needed: true, daily_departures: 7 }), port(4, "아는 곳", { location_needed: false, latitude: 34.5, longitude: 127 })] })));
  vi.stubGlobal("fetch", fetchMock);
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  await act(async () => root.render(<TransportReferenceList kind="ferry_port" />));
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals(); });

test("위치 확인이 필요한 항구만 시간표가 많은 순서로 보인다", async () => {
  expect(names()).toEqual(["적은 곳", "외국", "많은 곳", "아는 곳"]);
  await click("위치 확인 필요 2곳");
  expect(names()).toEqual(["많은 곳", "적은 곳"]);
  expect(host.textContent).toContain("하루 시간표 최대 7건");
  await click("위치 확인 필요 2곳");
  expect(names()).toHaveLength(4);
});

test("좌표를 저장하면 그 항구가 목록에서 빠진다", async () => {
  await click("아는 곳");
  expect(host.querySelector("form")).toBeNull();
  await click("위치 확인 필요 2곳");
  await click("많은 곳");
  await type('input[min="32"]', "34.7");
  await type('input[min="124"]', "127.5");
  await type('input[maxlength="500"]', "공식 터미널 주소로 확인");
  await click("좌표 저장");
  const [, request] = fetchMock.mock.calls.find(([url]) => String(url).includes("place-locations"))!;
  expect(JSON.parse(request.body)).toMatchObject({ kind: "ferry_port", provider_id: "SEA3", latitude: 34.7, longitude: 127.5 });
  expect(names()).toEqual(["적은 곳"]);
  expect(host.textContent).toContain("좌표를 저장했습니다");
});
