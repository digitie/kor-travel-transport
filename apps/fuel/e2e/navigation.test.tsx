// 뒤로 가기는 마지막에 연 것 하나만 닫고, 앱이 옮긴 지도는 직전 자리로 되돌린다.
// 새 창이나 지도를 옮기는 기능을 더하면 여기에 사례를 더한다(docs의 뒤로가기 표).
import type { ReactNode } from "react";
import { useImperativeHandle, type RefObject } from "react";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react/pure";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { MyCar, MyCarState } from "@web/lib/my-car";
import type { Camera, Coord, StationRef } from "../src/model";

type Control = {
  accessibilityRole?: string;
  accessibilityLabel?: string;
  children?: ReactNode;
  onPress?: () => void;
};
const Box = ({ children }: Control) => <div>{children}</div>;
/** 눈에 보이는 글. 낱말을 잇는 보이지 않는 문자는 뺀다. */
const Words = ({ children }: Control) => (
  <div>
    {typeof children === "string"
      ? children.replaceAll("\u2060", "")
      : children}
  </div>
);
const Press = (p: Control) => (
  <button aria-label={p.accessibilityLabel} onClick={p.onPress}>
    {p.children}
  </button>
);
const states = new Set<(state: string) => void>();
const opened = new Set<(event: { url: string }) => void>();
let dragged: (
  event: { translationY: number; velocityY: number },
  success: boolean,
) => void;
const drag = (translationY: number) =>
  act(async () => dragged({ translationY, velocityY: 0 }, true));
/** 맨 위 시트가 실제로 차지한 높이를 알린다. */
let measured: (height: number) => void = () => {};
const pressed: (() => boolean)[] = [];
/** 열린 Modal. Android는 맨 위의 Modal에 뒤로 가기를 준다. */
const modals: { close: () => void }[] = [];
const { useEffect, useRef } = await import("react");
function Modal({
  children,
  onRequestClose,
}: Control & { onRequestClose: () => void }) {
  const close = useRef(onRequestClose);
  useEffect(() => {
    close.current = onRequestClose;
  });
  // 다시 그려도 연 차례는 그대로다.
  useEffect(() => {
    const entry = { close: () => close.current() };
    modals.push(entry);
    return () => void modals.splice(modals.indexOf(entry), 1);
  }, []);
  return <div role="dialog">{children}</div>;
}
vi.mock("react-native", () => ({
  AppState: {
    currentState: "active",
    addEventListener(_: string, fn: (state: string) => void) {
      states.add(fn);
      return { remove: () => states.delete(fn) };
    },
  },
  BackHandler: {
    addEventListener(_: string, fn: () => boolean) {
      pressed.push(fn);
      return { remove: () => pressed.splice(pressed.indexOf(fn), 1) };
    },
  },
  Linking: {
    getInitialURL: async () => launchUrl,
    addEventListener(_: string, fn: (event: { url: string }) => void) {
      opened.add(fn);
      return { remove: () => opened.delete(fn) };
    },
    sendIntent: async () => {},
    openSettings: async () => {},
  },
  ToastAndroid: { show() {}, LONG: 1, SHORT: 0 },
  Alert: {
    alert: (_: string, _message: string, buttons: typeof alerted) => {
      alerted = buttons;
    },
  },
  useColorScheme: () => "light",
  useWindowDimensions: () => ({ width: 400, height: 800 }),
  Animated: {
    Value: class {},
    spring: () => ({ start() {} }),
    View: ({
      children,
      onLayout,
    }: Control & { onLayout?: (event: unknown) => void }) => {
      if (onLayout)
        measured = (height) =>
          onLayout({ nativeEvent: { layout: { height } } });
      return <Box>{children}</Box>;
    },
  },
  Modal,
  View: Box,
  Text: Words,
  ScrollView: Box,
  ActivityIndicator: () => null,
  Pressable: Press,
}));
vi.mock("react-native-safe-area-context", () => ({
  SafeAreaView: Box,
  SafeAreaProvider: Box,
  useSafeAreaInsets: () => ({ top: 0, bottom: 0, left: 0, right: 0 }),
}));
vi.mock("expo-status-bar", () => ({ StatusBar: () => null }));
vi.mock("react-native-gesture-handler", () => {
  // 시트의 끌기만 흉내 낸다. 끝난 손짓을 마지막에 만든 시트에 준다.
  const pan: object = new Proxy(
    {},
    {
      get: (_, name) => (fn: typeof dragged) => {
        if (name === "onEnd") dragged = fn;
        return pan;
      },
    },
  );
  return {
    GestureHandlerRootView: Box,
    GestureDetector: Box,
    Gesture: { Pan: () => pan },
  };
});
vi.mock(
  "lucide-react-native",
  () =>
    new Proxy(
      { __esModule: true },
      {
        get: (_, name) => (name === "then" ? undefined : () => null),
        has: () => true,
      },
    ),
);
vi.mock("@react-native-async-storage/async-storage", () => ({
  default: {
    getItem: async (key: string) =>
      key === "fuel.v1" ? saved : (stored.get(key) ?? null),
    setItem: async (key: string, value: string) => void stored.set(key, value),
    removeItem: async (key: string) => void stored.delete(key),
  },
}));

const expired = "만료";
const phase: { now: { phase: string; message?: string } } = {
  now: { phase: "ready" },
};
const watchers = new Set<() => void>();
const setPhase = (value: string, message?: string) => {
  phase.now = { phase: value, message };
  watchers.forEach((fn) => fn());
};
vi.mock("../src/auth", () => ({
  callback: "digitie-fuel://oauth",
  expired,
  snapshot: () => phase.now,
  subscribe(fn: () => void) {
    watchers.add(fn);
    return () => watchers.delete(fn);
  },
  verifySession: () => {},
  activeSession: () =>
    phase.now.phase === "ready" ? { controller: new AbortController() } : undefined,
  signOut: () => {},
}));
vi.mock("../src/api", () => ({
  get: async () => ({
    items: [],
    total: 0,
    fuel_statistics: [],
    fuel_center_sigungu: {
      sido_value: "11",
      sigungu_value: "11140",
      label: "서울 중구",
    },
  }),
  refresh: vi.fn(),
  car: {
    read: async () => {
      const { MyCarError } = await import("@web/lib/my-car");
      if (!mine.data) throw new MyCarError(404);
      const answer = mine.data;
      await mine.heldRead;
      return answer;
    },
    connect: async () => "https://login.example.test/authorize",
    finish: async (code: string) => {
      const { MyCarError } = await import("@web/lib/my-car");
      if (code !== "c".repeat(43)) throw new MyCarError(409);
      return { data: (mine.data = connected()), message: mine.stuck ? "앞 연결 확인 못 함" : "" };
    },
    change: async (_: string, values: Partial<MyCar>) =>
      (mine.data = {
        ...mine.data!,
        cars: mine.data!.cars.map((item) => ({ ...item, ...values })),
      }),
    refresh: async () => {
      const { MyCarError } = await import("@web/lib/my-car");
      if (!mine.data) throw new MyCarError(404);
      if (mine.busy) throw new MyCarError(429);
      const answer = mine.data;
      await mine.held;
      return answer;
    },
    disconnect: async () => {
      mine.data = none;
      return !mine.stuck;
    },
  },
}));
/** 내 차. 비어 있으면 허용하지 않은 계정이다. */
const mine: {
  data?: MyCarState;
  busy?: boolean;
  /** 다시 읽기의 답을 붙잡아 둔다. */
  held?: Promise<void>;
  /** 저장한 값을 묻는 조회의 답을 붙잡아 둔다. */
  heldRead?: Promise<void>;
  /** 현대자동차 쪽 해지가 안 된다. */
  stuck?: boolean;
} = {};
const car = (values: Partial<MyCar> = {}): MyCar => ({
  id: "1",
  name: "초록 차",
  kind: "gasoline",
  primary: true,
  fuel: "D047",
  range_km: 312,
  range_at: null,
  odometer_km: null,
  odometer_at: null,
  battery_percent: null,
  battery_at: null,
  plug: null,
  charging: null,
  charge_at: null,
  warnings: null,
  warnings_unknown: true,
  failed: [],
  ...values,
});
const openBrowser = vi.fn(
  async (_url: string, _callback: string, _options?: object) => ({}),
);
vi.mock("expo-web-browser", () => ({
  openAuthSessionAsync: (url: string, callback: string, options?: object) =>
    openBrowser(url, callback, options),
}));
vi.mock("../src/Login", () => ({ Login: () => <p>로그인</p> }));

/** 휴대전화의 위치. `found`는 지금 듣고 있는 화면에 위치를 준다. */
const gps = {
  granted: true,
  on: true,
  last: undefined as Coord | undefined,
};
/** 저장해 둔 필터. */
let saved: string | null = null;
const stored = new Map<string, string>();
/** 앱을 연 주소. 화면만 새로 만들어지면 Android가 같은 주소를 또 준다. */
let launchUrl: string | null = null;
const fixAt = ([longitude, latitude]: Coord) => ({
  timestamp: Date.now(),
  coords: { longitude, latitude, accuracy: 10 },
});
const fixes = new Set<(fix: unknown) => void>();
const found = (point: Coord) => fixes.forEach((fn) => fn(fixAt(point)));
vi.mock("expo-location", () => ({
  Accuracy: { High: 4 },
  getForegroundPermissionsAsync: async () => ({
    granted: gps.granted,
    canAskAgain: false,
    status: gps.granted ? "granted" : "denied",
  }),
  requestForegroundPermissionsAsync: async () => ({ granted: gps.granted }),
  hasServicesEnabledAsync: async () => gps.on,
  getLastKnownPositionAsync: async () => gps.last ? fixAt(gps.last) : null,
  getCurrentPositionAsync: () => new Promise(() => {}),
  watchPositionAsync: async (_: unknown, fn: (fix: unknown) => void) => {
    fixes.add(fn);
    return { remove: () => fixes.delete(fn) };
  },
}));
/** 마지막으로 뜬 알림의 단추. */
let alerted: { text: string; onPress?: () => void }[] = [];
const answer = (name: string) =>
  act(async () => alerted.find(({ text }) => text === name)?.onPress?.());
/** 다른 앱이나 설정, 권한 창이 화면을 덮었다가 사라진다. */
async function visit(change: () => void) {
  await act(async () => states.forEach((fn) => fn("background")));
  expect(text("로그인")).toBeNull();
  change();
  await act(async () => states.forEach((fn) => fn("active")));
}

const camera = (center: Coord, zoom: number): Camera => ({
  center,
  zoom,
  bounds: {
    west: center[0] - 0.01,
    east: center[0] + 0.01,
    south: center[1] - 0.01,
    north: center[1] + 0.01,
  },
});
let shown: Camera;
type MapProps = {
  map: RefObject<unknown>;
  initial: Camera;
  onChange: (camera: Camera) => void;
  onNavigate: () => void;
  onPress: (list: StationRef[]) => void;
};
let map: MapProps;
vi.mock("../src/Map", () => ({
  MapCanvas(props: MapProps) {
    map = props;
    shown = props.initial;
    useImperativeHandle(props.map, () => ({
      flyTo: ({ center, zoom }: Camera) => props.onChange(camera(center, zoom)),
      fitBounds: ({ sw, ne }: { sw: Coord; ne: Coord }) =>
        props.onChange(camera([(sw[0] + ne[0]) / 2, (sw[1] + ne[1]) / 2], 11)),
    }));
    return null;
  },
}));

const a: StationRef = { id: 1, name: "가 주유소", coordinate: [127.1, 37.1] };
const b: StationRef = { id: 2, name: "나 주유소", coordinate: [127.2, 37.2] };
vi.mock("../src/Board", () => ({
  useRanking: () => ({}),
  Board: (p: {
    open: (item: StationRef) => void;
    center: (point: Coord) => void;
    choose: () => void;
    mine?: boolean;
    product: string;
    notice?: ReactNode;
  }) => (
    <>
      {p.notice}
      {p.mine && <p>내 차의 {p.product}</p>}
      <button onClick={() => p.open(a)}>목록에서 가 열기</button>
      <button onClick={() => p.center(a.coordinate)}>목록에서 가로 이동</button>
      <button onClick={p.choose}>기준 유종</button>
    </>
  ),
}));
type Close = { onClose: () => void };
const region = {
  key: "11",
  label: "서울 중구",
  bounds: { west: 126.9, east: 127, south: 37.5, north: 37.6 },
};
vi.mock("../src/Filters", async () => {
  const { Sheet } = await import("../src/ui");
  return {
    Filters: ({ onClose }: Close) => (
      <Sheet title="유종과 필터" onClose={onClose}>
        <p>필터 창</p>
      </Sheet>
    ),
    Regions: (p: Close & { onSelect: (r: typeof region) => void }) => (
      <Sheet title="지역" onClose={p.onClose}>
        <button onClick={() => p.onSelect(region)}>중구로</button>
      </Sheet>
    ),
  };
});
vi.mock("../src/Station", async () => {
  const { Sheet } = await import("../src/ui");
  return {
    Station: (
      p: Close & { id: number; onCenter: (x: number, y: number) => void },
    ) => (
      <Sheet title="상세" onClose={p.onClose}>
        <p>상세 {p.id}</p>
        <button onClick={() => p.onCenter(127.3, 37.3)}>지도에서 보기</button>
      </Sheet>
    ),
  };
});
vi.mock("../src/viewport/PriceChart", () => ({ PriceChart: () => null }));
vi.mock("../src/Statistics", async () => {
  const { Sheet } = await import("../src/ui");
  return {
    Statistics: ({ onClose }: Close) => (
      <Sheet title="전체 통계" onClose={onClose}>
        <p>전체 통계 창</p>
      </Sheet>
    ),
  };
});

const press = (name: string | RegExp) =>
  act(async () => void fireEvent.click(screen.getByRole("button", { name })));
/** 창이 있으면 맨 위의 창이, 없으면 앱이 받는다. false면 앱을 나간다. */
async function back() {
  let handled = true;
  await act(async () => {
    const top = modals.at(-1);
    if (top) top.close();
    else handled = pressed.some((fn) => fn());
  });
  return handled;
}
const text = (value: string | RegExp) => screen.queryByText(value);
const at = () => ({ center: shown.center, zoom: shown.zoom });

beforeEach(async () => {
  phase.now = { phase: "ready" };
  launchUrl = null;
  gps.granted = gps.on = true;
  gps.last = undefined;
  mine.data = undefined;
  await startApp();
});
async function startApp() {
  const { default: App } = await import("../src/App");
  await act(async () => void render(<App />));
  await act(async () => map.onChange(camera([127, 37], 12)));
}
/** 내 차가 있는 계정으로 다시 연다. */
async function withCar(data: MyCarState, prefs: string | null = null) {
  await close();
  phase.now = { phase: "ready" };
  stored.clear();
  saved = prefs;
  mine.busy = mine.stuck = false;
  mine.held = mine.heldRead = undefined;
  mine.data = data;
  await startApp();
}
const connected = (values?: Partial<MyCar>): MyCarState => ({
  state: "connected",
  notice: null,
  listed: true,
  reading: false,
  cars: [car(values)],
});
const none: MyCarState = {
  state: "none",
  notice: null,
  listed: false,
  reading: false,
  cars: [],
};
/** 로그아웃해 보던 자리와 받은 자료를 지우고 닫는다. */
async function close() {
  await act(async () => setPhase("guest"));
  cleanup();
  modals.length = pressed.length = 0;
}
afterEach(async () => {
  await close();
  fixes.clear();
  expect(stored.has("fuel.kept.v1")).toBe(false);
});
const start = { center: [127, 37], zoom: 12 };

it("아무것도 열지 않은 첫 화면에서는 앱을 나간다", async () => {
  expect(await back()).toBe(false);
  expect(screen.queryByRole("button", { name: "이전 위치로" })).toBeNull();
});

it("목록에서 주유소로 옮긴 지도는 뒤로 가기나 단추로 직전 위치에 돌아간다", async () => {
  await press("목록에서 가로 이동");
  expect(at()).toEqual({ center: a.coordinate, zoom: 16 });
  expect(await back()).toBe(true);
  expect(at()).toEqual(start);
  await press("목록에서 가로 이동");
  await press("이전 위치로");
  expect(at()).toEqual(start);
  expect(screen.queryByRole("button", { name: "이전 위치로" })).toBeNull();
  expect(await back()).toBe(false);
});

it("여러 번 옮기면 옮긴 차례의 반대로 하나씩 돌아간다", async () => {
  await press("목록에서 가로 이동");
  await act(async () => {
    map.onNavigate();
    map.onChange(camera([127.15, 37.15], 18));
  });
  await back();
  expect(at()).toEqual({ center: a.coordinate, zoom: 16 });
  await back();
  expect(at()).toEqual(start);
});

it("고른 지역이 있어도 같은 곳을 다시 누르면 뒤로 가기가 헛돌지 않는다", async () => {
  for (let again = 2; again--; ) {
    await press(/^지역 이동/);
    await press("중구로");
  }
  await press("목록에서 가로 이동");
  await press("목록에서 가로 이동");
  await back();
  expect(shown.zoom).toBe(11);
  expect(screen.getByRole("button", { name: "지역 해제" })).toBeTruthy();
  await back();
  expect(at()).toEqual(start);
  expect(await back()).toBe(false);
});

it("지역으로 옮긴 뒤에는 지도와 고른 지역이 함께 돌아온다", async () => {
  await press(/^지역 이동/);
  await press("중구로");
  expect(text("중구로")).toBeNull();
  expect(shown.zoom).toBe(11);
  expect(screen.getByRole("button", { name: "지역 해제" })).toBeTruthy();
  await back();
  expect(at()).toEqual(start);
  expect(screen.queryByRole("button", { name: "지역 해제" })).toBeNull();
  expect(text("중구로")).toBeNull();
});

it("내 위치로 옮긴 뒤 돌아온다. 처음 위치를 찾아 옮긴 것은 남기지 않는다", async () => {
  await act(async () => found([126.5, 36.5]));
  expect(await back()).toBe(false);
  gps.last = [128, 36];
  await press("내 위치");
  // 저장된 위치 뒤에 온 정확한 위치는 같은 이동이다.
  await act(async () => found([128.001, 36]));
  expect(shown.center).toEqual([128.001, 36]);
  await back();
  expect(shown.center).toEqual([126.5, 36.5]);
  expect(await back()).toBe(false);
});

it("상세는 지도보다 먼저 닫히고 지도는 그대로다", async () => {
  await press("목록에서 가로 이동");
  await press("목록에서 가 열기");
  await back();
  expect(text("상세 1")).toBeNull();
  expect(at()).toEqual({ center: a.coordinate, zoom: 16 });
  await back();
  expect(at()).toEqual(start);
});

it("겹친 주유소에서 연 상세를 닫으면 겹친 목록으로 돌아간다", async () => {
  await act(async () => map.onPress([a, b]));
  await press(/나 주유소/);
  expect(text("상세 2")).toBeTruthy();
  await back();
  expect(text("상세 2")).toBeNull();
  expect(text("겹친 주유소")).toBeTruthy();
  await back();
  expect(text("겹친 주유소")).toBeNull();
  expect(await back()).toBe(false);
});

it("범위 통계에서 연 분포와 전체 통계는 연 순서대로 하나씩 닫힌다", async () => {
  await press("유가 통계");
  await press(/가격 분포와 지역 평균 비교/);
  expect(text("시군구 가격 분포")).toBeTruthy();
  await act(
    async () =>
      void fireEvent.click(
        screen.getAllByRole("button", { name: /지역·기간별 전체 통계/ }).at(-1)!,
      ),
  );
  expect(text("전체 통계 창")).toBeTruthy();
  await back();
  expect(text("전체 통계 창")).toBeNull();
  expect(text("시군구 가격 분포")).toBeTruthy();
  await back();
  expect(text("시군구 가격 분포")).toBeNull();
  expect(text("현재 지도 범위 통계")).toBeTruthy();
  await back();
  expect(text("현재 지도 범위 통계")).toBeNull();
  expect(await back()).toBe(false);
});

it.each([
  [/^유종과 필터/, "필터 창"],
  [/^지역 이동/, "중구로"],
  ["지도 종류", "위성"],
  ["기준 유종", "목록 기준 유종"],
  ["로그아웃", "유가 지도에서 로그아웃할까요?"],
])("%s 창은 뒤로 가기로 그 창만 닫힌다", async (name, inside) => {
  await press("목록에서 가로 이동");
  await press(name);
  expect(text(inside)).toBeTruthy();
  await back();
  expect(text(inside)).toBeNull();
  expect(at()).toEqual({ center: a.coordinate, zoom: 16 });
});

it("위치를 켜고 돌아오면 지도가 내 위치로 가고, 뒤로 가면 떠난 자리다", async () => {
  await act(async () => found([126.5, 36.5]));
  await act(async () => map.onChange(camera([127, 37], 12)));
  gps.on = false;
  await press("내 위치");
  await answer("설정");
  await visit(() => (gps.on = true));
  await act(async () => found([128, 36]));
  expect(shown.center).toEqual([128, 36]);
  await back();
  expect(at()).toEqual(start);
  expect(await back()).toBe(false);
});

it("첫 권한 창에 답하고 돌아와도 처음 위치로 가고, 물음을 물리면 지도를 옮기지 않는다", async () => {
  await visit(() => {});
  await act(async () => found([126.5, 36.5]));
  expect(shown.center).toEqual([126.5, 36.5]);
  await act(async () => map.onChange(camera([127, 37], 12)));
  gps.on = false;
  await press("내 위치");
  await answer("취소");
  await visit(() => (gps.on = true));
  await act(async () => found([128, 36]));
  expect(at()).toEqual(start);
});

it("위치를 찾는 동안 연 창은 닫히지 않고, 뒤로 가면 창부터 닫힌다", async () => {
  await press("내 위치");
  await press(/^지역 이동/);
  await act(async () => found([128, 36]));
  expect(shown.center).toEqual([128, 36]);
  expect(text("중구로")).toBeTruthy();
  await back();
  expect(text("중구로")).toBeNull();
  expect(shown.center).toEqual([128, 36]);
  await back();
  expect(at()).toEqual(start);
});

it("이미 그 자리면 다시 눌러도 돌아갈 자리를 더 남기지 않는다", async () => {
  await press("목록에서 가로 이동");
  await press("목록에서 가로 이동");
  await back();
  expect(at()).toEqual(start);
  for (let again = 2; again--; ) {
    await press("내 위치");
    await act(async () => found([128, 36]));
  }
  await back();
  expect(at()).toEqual(start);
});

it("크게 펼친 상세는 뒤로 가기와 밀기로 먼저 줄고, X는 바로 닫는다", async () => {
  await press("목록에서 가 열기");
  for (const shrink of [back, () => drag(400)]) {
    await drag(-100);
    await shrink();
    expect(text("상세 1")).toBeTruthy();
  }
  await back();
  expect(text("상세 1")).toBeNull();
  await press("목록에서 가 열기");
  await drag(-100);
  await press("닫기");
  expect(text("상세 1")).toBeNull();
});

it("내용이 짧아 위로 밀어도 커지지 않은 시트는 뒤로 가기 한 번에 닫힌다", async () => {
  for (const [height, open] of [
    [500, false],
    [800, true],
  ] as const) {
    await press("목록에서 가 열기");
    await drag(-100);
    measured(height);
    await back();
    expect(Boolean(text("상세 1"))).toBe(open);
  }
  await back();
  expect(text("상세 1")).toBeNull();
});

it("다른 앱에 다녀와도 보던 지도와 열린 창, 돌아갈 자리가 남는다", async () => {
  await press("목록에서 가로 이동");
  await press("목록에서 가 열기");
  const before = text("상세 1");
  await visit(() => {});
  // 화면을 내렸다 다시 만들지 않는다.
  expect(before).toBeTruthy();
  expect(text("상세 1")).toBe(before);
  expect(at()).toEqual({ center: a.coordinate, zoom: 16 });
  await back();
  await back();
  expect(at()).toEqual(start);
});

it.each([
  ["Android가 화면만 새로 만들어도", false, 0, true],
  ["앱이 꺼졌다 30분 안에 다시 켜져도", true, 29, true],
  ["꺼진 지 30분이 넘었으면", true, 31, false],
])("%s 보던 지도와 열린 창이 남는지 (%#)", async (_, killed, minutes, left) => {
  await press("목록에서 가로 이동");
  await press("목록에서 가 열기");
  await act(async () => states.forEach((fn) => fn("background")));
  cleanup();
  modals.length = pressed.length = 0;
  if (killed) vi.resetModules();
  vi.useFakeTimers({
    toFake: ["Date"],
    now: Date.now() + minutes * 60_000,
  });
  try {
    const { default: App } = await import("../src/App");
    await act(async () => void render(<App />));
  } finally {
    vi.useRealTimers();
  }
  expect(Boolean(text("상세 1"))).toBe(left);
  if (!left) return;
  expect(at()).toEqual({ center: a.coordinate, zoom: 16 });
  await back();
  expect(text("상세 1")).toBeNull();
  await back();
  expect(at()).toEqual(start);
});

it("링크로 연 뒤 화면만 새로 만들어지면 보던 창을 두고, 앱을 나갔다가 같은 링크를 누르면 다시 연다", async () => {
  const reopen = async () => {
    cleanup();
    modals.length = pressed.length = 0;
    await startApp();
  };
  launchUrl =
    "https://fuel.digitie.mywire.org/?station=1&latitude=37.4&longitude=127&product=D047";
  await reopen();
  expect(text("상세 1")).toBeTruthy();
  await back();
  expect(text("상세 1")).toBeNull();
  await reopen();
  expect(text("상세 1")).toBeNull();
  expect(await back()).toBe(false);
  await reopen();
  expect(text("상세 1")).toBeTruthy();
  // 로그인이 만료돼 다시 로그인하면 누른 링크를 연다.
  await act(async () => setPhase("busy"));
  await act(async () => setPhase("guest", expired));
  await act(async () => setPhase("ready"));
  expect(text("상세 1")).toBeTruthy();
  // 로그아웃하면 앞 사람이 연 링크도 지운다.
  await act(async () => setPhase("busy"));
  await act(async () => setPhase("guest"));
  await act(async () => setPhase("ready"));
  expect(text("상세 1")).toBeNull();
});

it("로그아웃한 뒤 다시 로그인하면 앞 사람이 보던 화면을 되살리지 않는다", async () => {
  await press("목록에서 가 열기");
  await act(async () => setPhase("guest"));
  await act(async () => setPhase("ready"));
  expect(text("상세 1")).toBeNull();
});

it("허용하지 않은 계정에는 내 차의 흔적이 없다", async () => {
  expect(screen.queryByText(/내 차/)).toBeNull();
});

it("내 차 화면과 기름 종류, 연결 끊기 확인은 연 순서대로 하나씩 닫힌다", async () => {
  await withCar(connected());
  await press("내 차 312km");
  await press("초록 차 기름 종류, 경유");
  expect(text("고급유")).toBeTruthy();
  expect(await back()).toBe(true);
  expect(text("고급유")).toBeNull();
  await press("연결 끊기");
  expect(text("연결을 끊을까요?")).toBeTruthy();
  await back();
  expect(text("연결을 끊을까요?")).toBeNull();
  expect(text("대표 차")).toBeTruthy();
  await back();
  expect(text("대표 차")).toBeNull();
  expect(await back()).toBe(false);
});

it("보던 중에 쓸 수 없는 계정이 되면 차 정보와 화면을 바로 치운다", async () => {
  await withCar(connected());
  await press("내 차 312km");
  mine.data = undefined;
  await press("다시 읽기");
  expect(text("초록 차")).toBeNull();
  expect(screen.queryByText(/내 차/)).toBeNull();
  expect(modals).toHaveLength(0);
  expect(await back()).toBe(false);
});

it("쓸 수 없는 계정이 된 뒤에 늦게 온 답이 차를 다시 띄우지 않는다", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "setInterval", "clearInterval", "clearTimeout"] });
  try {
    // 첫 읽기를 마치는 중이라 5초마다 다시 읽는다.
    await withCar({ ...connected(), reading: true });
    await press("내 차 312km");
    let answer = () => {};
    mine.held = new Promise((done) => (answer = done));
    await press("다시 읽기");
    mine.data = undefined;
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await vi.waitFor(() => expect(text("초록 차")).toBeNull());
    await act(async () => {
      answer();
      await vi.dynamicImportSettled();
    });
    await act(() => vi.advanceTimersByTimeAsync(100));
    expect(screen.queryByText(/내 차/)).toBeNull();
    expect(modals).toHaveLength(0);
  } finally {
    vi.useRealTimers();
  }
});

it("연결을 끊은 뒤에 늦게 온 조회가 차를 다시 띄우지 않고, 끝난 읽기는 새 값을 보인다", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "setInterval", "clearInterval", "clearTimeout"] });
  try {
    await withCar({ ...connected(), reading: true });
    await press("내 차 312km");
    expect(text("새 값을 읽는 중입니다. 끝나면 바로 보여 드립니다.")).toBeTruthy();
    mine.data = { ...connected({ range_km: 48 }), reading: true };
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await vi.waitFor(() => expect(text("48km")).toBeTruthy());
    let answer = () => {};
    mine.heldRead = new Promise((done) => (answer = done));
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await press("연결 끊기");
    const [confirm] = screen.getAllByRole("button", { name: "연결 끊기" });
    await act(async () => void fireEvent.click(confirm));
    await vi.waitFor(() => expect(text("초록 차")).toBeNull());
    await act(async () => {
      answer();
      await vi.dynamicImportSettled();
    });
    await act(() => vi.advanceTimersByTimeAsync(100));
    expect(text("초록 차")).toBeNull();
    expect(text("블루링크에 등록한 차를 연결하세요")).toBeTruthy();
  } finally {
    vi.useRealTimers();
  }
});

it("개발자 콘솔에 등록하지 않은 차는 잠시 뒤 다시 하라고 하지 않는다", async () => {
  await withCar({
    ...connected({ range_km: null, failed: ["range", "unregistered"] }),
    notice: "read_failed",
  });
  await press("내 차");
  expect(
    text(
      "현대자동차 개발자 콘솔에 등록하지 않은 차입니다. 콘솔에 등록한 뒤 다시 읽어 주세요.",
    ),
  ).toBeTruthy();
  expect(text(/잠시 뒤/)).toBeNull();
});

it("읽지 못한 값은 없는 값과 다르게 알린다", async () => {
  await withCar({
    ...connected({ range_km: null, failed: ["range"] }),
    notice: "read_failed",
  });
  await press("내 차");
  expect(text("주행 가능 거리를 읽지 못했습니다")).toBeTruthy();
  expect(
    text("일부 값을 읽지 못했습니다. 잠시 뒤 다시 읽어 주세요."),
  ).toBeTruthy();
  for (const wrong of [/마지막 값/, /주행 가능 거리 없음/, /운행한 뒤/])
    expect(text(wrong)).toBeNull();
});

it("현대자동차 쪽 해지를 확인하지 못했으면 알린다", async () => {
  await withCar(connected());
  await press("내 차 312km");
  mine.stuck = true;
  await press("연결 끊기");
  // 확인 창의 단추가 화면 아래의 단추보다 앞에 그려진다.
  const [confirm] = screen.getAllByRole("button", { name: "연결 끊기" });
  await act(async () => void fireEvent.click(confirm));
  expect(text("초록 차")).toBeNull();
  expect(text(/현대자동차 쪽 해지는 확인하지 못했습니다/)).toBeTruthy();
});

it("정보 제공에 동의하지 않았으면 안내만 보인다", async () => {
  await withCar({
    state: "connected",
    notice: "consent",
    listed: false,
    reading: false,
    cars: [],
  });
  await press("내 차");
  expect(
    text("현대자동차에서 차 정보 제공에 동의해야 값을 볼 수 있습니다."),
  ).toBeTruthy();
  expect(text("블루링크에 등록한 차가 없습니다.")).toBeNull();
});

it("첫 읽기가 길어지거나 실패하면 차가 없다고 하지 않는다", async () => {
  const waiting: MyCarState = { ...connected(), listed: false, cars: [] };
  for (const [data, message] of [
    [{ ...waiting, reading: true }, "차 정보를 읽는 중입니다."],
    [
      { ...waiting, notice: "read_failed" },
      "아직 차 정보를 읽지 못했습니다. 잠시 뒤 다시 읽어 주세요.",
    ],
  ] as [MyCarState, string][]) {
    await withCar(data);
    await press("내 차");
    expect(text(message)).toBeTruthy();
    expect(text("블루링크에 등록한 차가 없습니다.")).toBeNull();
  }
  await withCar({ ...waiting, listed: true });
  await press("내 차");
  expect(text("블루링크에 등록한 차가 없습니다.")).toBeTruthy();
});

it("방금 읽었다는 답이면 저장한 값으로 맞춘 뒤 알린다", async () => {
  await withCar(connected());
  await press("내 차 312km");
  mine.data = connected({ range_km: 300 });
  mine.busy = true;
  await press("다시 읽기");
  expect(text("300km")).toBeTruthy();
  expect(text("방금 읽었습니다. 잠시 뒤 다시 읽어 주세요.")).toBeTruthy();
});

it("저장한 유종은 하나든 전체든 내 차의 기름이 덮지 않는다", async () => {
  for (const products of [["B027"], []]) {
    await withCar(connected(), JSON.stringify({ products, picked: true }));
    expect(screen.getByRole("button", { name: "내 차 312km" })).toBeTruthy();
    expect(screen.queryByText(/내 차의/)).toBeNull();
  }
});

it("유종을 고른 적이 없으면 내 차의 기름으로 시작하고 차의 값을 바꾸면 따라간다", async () => {
  await withCar(connected());
  expect(text("내 차의 D047")).toBeTruthy();
  expect(screen.queryByText("주유 경고등이 켜졌습니다")).toBeNull();
  await press("내 차 312km");
  await press("초록 차 기름 종류, 경유");
  await press("고급유");
  await back();
  expect(text("내 차의 B034")).toBeTruthy();
});

it("주유 경고등이 켜졌을 때만 목록 위에 카드가 있다", async () => {
  await withCar(connected({ range_km: 48, warnings: ["low_fuel"] }));
  await press(/^주유 경고등이 켜졌습니다/);
  expect(text("대표 차")).toBeTruthy();
  await back();
  expect(text("대표 차")).toBeNull();
  await press("내 차 48km, 주유 경고등이 켜졌습니다");
  expect(text("대표 차")).toBeTruthy();
});

it("현대자동차에 다녀오면 이어서 연결하고, 실패하면 까닭을 알린다", async () => {
  await withCar(none);
  await press("내 차 연결");
  await press("현대자동차 계정으로 연결");
  expect(openBrowser).toHaveBeenCalledWith(
    "https://login.example.test/authorize",
    "digitie-fuel://car",
    { createTask: false },
  );
  const comeBack = (query: string) =>
    visit(() =>
      opened.forEach((fn) => fn({ url: "digitie-fuel://car?" + query })),
    );
  await comeBack("car_error=denied");
  expect(text("현대자동차 로그인을 마치지 않았습니다.")).toBeTruthy();
  // 최근 앱에서 다시 열 때 또 오는 지난 링크는 받지 않는다.
  await press("뒤로");
  await comeBack("car_error=denied");
  await screen.findByRole("button", { name: "내 차 연결" });
  expect(modals).toHaveLength(0);
  await press("내 차 연결");
  await press("현대자동차 계정으로 연결");
  await comeBack("car_code=" + "x".repeat(43));
  expect(text("연결 시간이 지났습니다. 다시 연결해 주세요.")).toBeTruthy();
  await press("현대자동차 계정으로 연결");
  mine.stuck = true;
  await comeBack("car_code=" + "c".repeat(43));
  expect(text("대표 차")).toBeTruthy();
  expect(text("앞 연결 확인 못 함")).toBeTruthy();
  await press("뒤로");
  expect(text("대표 차")).toBeNull();
  expect(screen.getByRole("button", { name: "내 차 312km" })).toBeTruthy();
});
