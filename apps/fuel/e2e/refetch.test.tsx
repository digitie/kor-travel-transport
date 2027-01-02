// 다른 앱에 다녀와 자료를 다시 읽는 동안과 실패한 뒤에도 창에서 보던 값과 고른 것이 남는다.
import type { ReactNode } from "react";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react/pure";
import {
  QueryClient,
  QueryClientProvider,
  focusManager,
} from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { sampleDistribution } from "@web/lib/fuel-price-distribution.fixture";

const load = vi.fn();
type Control = {
  accessibilityRole?: string;
  accessibilityLabel?: string;
  children?: ReactNode;
  onPress?: () => void;
};
const box = ({ children }: Control) => <div>{children}</div>;
const nothing = () => null;
vi.mock("../src/api", () => ({ get: load }));
vi.mock("react-native", () => ({
  StyleSheet: { create: (styles: object) => styles },
  useColorScheme: () => "light",
  View: box,
  Text: box,
  ActivityIndicator: ({ accessibilityLabel }: Control) => (
    <div role="status">{accessibilityLabel}</div>
  ),
  Pressable: (p: Control) => (
    <button
      role={p.accessibilityRole}
      aria-label={p.accessibilityLabel}
      onClick={p.onPress}
    >
      {p.children}
    </button>
  ),
}));
vi.mock("react-native-svg", () => ({
  default: nothing,
  Circle: nothing,
  Line: nothing,
  Path: nothing,
}));
vi.mock("react-native-gesture-handler", () => ({}));
vi.mock("react-native-safe-area-context", () => ({}));
vi.mock("lucide-react-native", () => ({
  ArrowLeft: nothing,
  ChartNoAxesCombined: nothing,
  Check: nothing,
  ChevronDown: nothing,
  ChevronRight: nothing,
  ChevronUp: nothing,
  X: nothing,
}));
vi.mock("../src/ui", async (actual) => ({
  ...(await actual<object>()),
  Sheet: box,
}));
vi.mock("../src/viewport/PriceChart", () => ({
  PriceChart: () => <p>분포 그래프</p>,
}));

const now = Date.now();
const day = (ago: number) => new Date(now - ago * 86_400_000).toISOString();
const history = {
  station_id: 101,
  source: "opinet_browser",
  source_revision: "r",
  source_last_success_at: day(0),
  window: { from_at: day(30), to_at: day(0) },
  items: Array.from({ length: 29 }, (_, i) =>
    ["B027", "D047"].map((product_code) => ({
      product_code,
      price: 1600 + i,
      observed_at: day(i + 0.5),
    })),
  ).flat(),
  has_more: false,
  next_cursor: null,
};
let client: QueryClient | undefined;
async function open(children: ReactNode) {
  const queries = (client = new QueryClient());
  await act(
    async () =>
      void render(
        <QueryClientProvider client={queries}>{children}</QueryClientProvider>,
      ),
  );
}
async function away() {
  await act(async () => focusManager.setFocused(false));
  await act(async () => focusManager.setFocused(true));
}
const press = (name: string | RegExp) =>
  act(async () => void fireEvent.click(screen.getByRole("button", { name })));
beforeEach(() => focusManager.setFocused(true));
afterEach(() => {
  cleanup();
  client?.clear();
  load.mockReset();
});

it("가격 이력에서 펼친 쪽은 다시 읽는 동안과 실패, 성공한 뒤에도 그대로다", async () => {
  const { History } = await import("../src/station/History");
  load.mockResolvedValue(history);
  await open(<History id={101} />);
  await screen.findByText(/최근 수집 성공/);
  await press(/^관측값 표/);
  await press("다음");
  expect(screen.getByText("2 / 3")).toBeTruthy();
  const gate = Promise.withResolvers<unknown>();
  load.mockReturnValueOnce(gate.promise);
  await away();
  expect(load).toHaveBeenCalledTimes(2);
  expect(screen.getByText("2 / 3")).toBeTruthy();
  expect(screen.queryByRole("status")).toBeNull();
  await act(async () => gate.reject(Error("연결 실패")));
  await screen.findByText(/가격 이력 정보를 불러오지 못했습니다/);
  expect(screen.getByText("2 / 3")).toBeTruthy();
  // 기록이 한 쪽으로 줄었으면 있는 쪽을 보인다.
  load.mockResolvedValue({ ...history, items: history.items.slice(0, 20) });
  await away();
  expect(await screen.findByText("1 / 1")).toBeTruthy();
});

it("가격 분포는 다시 읽는 동안과 실패한 뒤에도 보던 값을 둔다", async () => {
  const { Distribution } = await import("../src/viewport/Distribution");
  load.mockResolvedValue(sampleDistribution);
  await open(
    <Distribution
      region={{ sido_value: "15", sigungu_value: "1501", label: "옥천군" }}
      initialProduct="B027"
      onStats={() => {}}
    />,
  );
  expect(await screen.findByText("분포 그래프")).toBeTruthy();
  const gate = Promise.withResolvers<unknown>();
  load.mockReturnValueOnce(gate.promise);
  await away();
  expect(load).toHaveBeenCalledTimes(2);
  expect(screen.getByText("분포 그래프")).toBeTruthy();
  await act(async () => gate.reject(Error("연결 실패")));
  expect(
    await screen.findByText("가격 분포를 불러오지 못했습니다."),
  ).toBeTruthy();
  expect(screen.getByText("분포 그래프")).toBeTruthy();
  await press("다시 시도");
  await vi.waitFor(() =>
    expect(screen.queryByText("가격 분포를 불러오지 못했습니다.")).toBeNull(),
  );
});

it("지도 범위 통계 창은 다시 읽는 동안과 실패한 뒤에도 보던 값을 둔다", async () => {
  const { ViewportStats } = await import("../src/ViewportStats");
  const stats = (props: {
    pending: boolean;
    failed: boolean;
    data?: object;
  }) => (
    <ViewportStats
      products={["B027"]}
      filterQuery=""
      onStats={() => {}}
      onClose={() => {}}
      {...(props as object as { data: undefined })}
    />
  );
  const data = {
    fuel_statistics: [],
    fuel_regions: [],
    fuel_prices_stale: false,
    fuel_prices_last_refreshed_at: day(0),
  };
  const view = render(stats({ pending: true, failed: false }));
  expect(screen.getByText("통계 조회 중…")).toBeTruthy();
  view.rerender(stats({ data, pending: false, failed: false }));
  expect(screen.getByText(/^가격 갱신/)).toBeTruthy();
  view.rerender(stats({ data, pending: false, failed: true }));
  expect(screen.getByText(/^가격 갱신/)).toBeTruthy();
  expect(
    screen.getByText("지도 범위 통계를 불러오지 못했습니다."),
  ).toBeTruthy();
});
