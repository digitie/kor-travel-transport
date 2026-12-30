// @vitest-environment jsdom
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Place } from "@/lib/journey";
import { TransportReferenceList } from "./transport-reference-list";

vi.mock("next/dynamic", () => ({ default: () => function MapFixture({ places, onSelectPlace, details, toolbar, feedback }: {
  places: Place[]; onSelectPlace: (place: Place) => void; details?: ReactNode; toolbar: ReactNode; feedback: ReactNode;
}) {
  return <>{toolbar}{feedback}<nav>{places.map(place =>
    <button key={place.id} onClick={() => onSelectPlace(place)}>{place.provider_id}</button>)}</nav><aside>{details}</aside></>;
} }));
vi.mock("./rail-timetables", () => ({ RailTimetables: () => null }));

const ports = Array.from({ length: 6 }, (_, i) => ({
  id: i + 80, provider_id: "SEA" + i, name: "육도", kind: "ferry_port", source: "data_go_kr_maritime",
  longitude: 126 + i / 10, latitude: 36.3, prices: [], line_names: [], facilities: [], updated_at: "2026-12-23T00:00:00Z",
}));
let root: Root, host: HTMLDivElement;
let requests: string[];
let delayed: Promise<void> | undefined;
let fail = false;
const markers = () => [...host.querySelectorAll("nav button")].map(button => button.textContent);
const select = (i: number) => act(async () => {
  [...host.querySelectorAll<HTMLButtonElement>("nav button")].find(button => button.textContent === "SEA" + i)!.click();
});
const detail = () => host.querySelector("aside")!.textContent;
const comparison = () => host.querySelector("#ferry-comparison")!.textContent;

beforeEach(async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  requests = []; delayed = undefined; fail = false;
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    if (url.includes("features/places")) return Response.json({ items: ports });
    const params = new URL(url, location.origin).searchParams;
    const ids = params.get("port_ids")!, date = params.get("date");
    requests.push(ids);
    if (delayed) await delayed;
    if (fail) return Response.json({}, { status: 503 });
    const codes = ids.split(",");
    return Response.json({ service_date: date, missing_port_ids: codes.filter(code => code === "SEA3"),
      items: codes.reverse().filter(code => code !== "SEA3").map(code => ({
        port_id: code, service_date: date, fetched_at: "2026-12-23T00:00:00Z",
        items: code === "SEA4" ? [] : [{ vessel_name: code + "호", departure_planned_time: "0930" }],
      })) });
  }));
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  await act(async () => root.render(<TransportReferenceList kind="ferry_port" />));
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals(); });

test("첫 항구를 고른 뒤에도 나머지 마커와 비교 순서를 유지하고 재선택 시 그 항구만 상세에 보인다", async () => {
  const initial = ports.map(port => port.provider_id);
  expect(markers()).toEqual(initial);
  await select(1);
  expect(markers()).toEqual(initial);
  await select(0);
  expect(detail()).toContain("SEA0호");
  expect(detail()).not.toContain("SEA1호");
  expect(comparison()).toMatch(/SEA1호.*SEA0호/);
  await select(1);
  expect(detail()).toContain("SEA1호");
  expect(detail()).not.toContain("SEA0호");
  expect(requests).toEqual(["SEA1", "SEA1,SEA0"]);
});

test("이전 요청이 늦게 끝나도 새 항구 시간표를 유지하고 실패 후 새로고침한다", async () => {
  let release!: () => void;
  delayed = new Promise<void>(resolve => { release = resolve; });
  await select(0);
  delayed = undefined;
  await select(1);
  await act(async () => release());
  expect(detail()).toContain("SEA1호");
  expect(comparison()).toContain("SEA1호");
  fail = true;
  await select(2);
  expect(detail()).not.toContain("SEA1호");
  expect(host.textContent).toContain("저장된 운항 정보를 불러오지 못했습니다");
  fail = false;
  await act(async () => [...host.querySelectorAll("button")].find(button => button.textContent?.includes("새로고침"))!.click());
  expect(detail()).toContain("SEA2호");
  expect(comparison()).toMatch(/SEA0호.*SEA1호.*SEA2호/);
});

test("미수집과 빈 저장본을 구분하고 여섯째 항구는 기존 다섯 곳을 바꾸지 않고 조회한다", async () => {
  for (let i = 0; i < 4; i++) await select(i);
  expect(detail()).toContain("아직 수집 중");
  await select(4);
  expect(detail()).toContain("등록된 운항편이 없습니다");
  await select(5);
  expect(detail()).toContain("SEA5호");
  expect(comparison()).not.toContain("SEA5호");
  expect(requests.slice(-2)).toEqual(["SEA0,SEA1,SEA2,SEA3,SEA4", "SEA5"]);
  await select(2);
  expect(detail()).toContain("SEA2호");
  expect(requests).toHaveLength(6);
});
