// 실제 App → Login → 네이티브 또는 브라우저 인증 → 교환 → 지도 조회를 구동한다.
// 네이티브 기능·지도·비인증 패널·외부 통신은 대체하고 기기 저장소는 앱 재기동 사이에 유지한다.
import { createHash, randomBytes } from "node:crypto";
import type { ReactNode } from "react";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react/pure";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const auth = "https://fuel-api.digitie.mywire.org/map-auth/fuel-android/";
const places = "https://fuel-api.digitie.mywire.org/v1/transport/fuel/places";
const car = "https://fuel-api.digitie.mywire.org/v1/my-car/fuel-android";
const google = "https://accounts.google.com/o/oauth2/v2/auth?state=test";
const callback = "digitie-fuel://oauth";
const key = "fuel.android.session.v1";
const login = "Google로 로그인";
const shared =
  "https://fuel.digitie.mywire.org/?station=101&latitude=37.4&longitude=127&product=D047";
const states = new Set<(state: string) => void>();
const links = new Set<(event: { url: string }) => void>();
const store = new Map<string, string>();
const browser = vi.fn();
const nativeModule = vi.fn();
const signIn = vi.fn();
const clear = vi.fn();
const clientId = "fuel.example.test";
let nonce: string | undefined;
let idToken: string | undefined;
let nativeSupported = false;
const send = vi.fn();
const save = vi.fn(async (name: string, value: string) => {
  store.set(name, value);
});
const remove = vi.fn(async (name: string) => {
  store.delete(name);
});
const network = vi.fn(() => {
  throw Error("외부 요청 금지");
});

vi.mock("expo-modules-core", () => ({
  requireOptionalNativeModule: nativeModule,
}));
vi.mock("expo/fetch", () => ({ fetch: send }));
vi.mock("expo-web-browser", () => ({ openAuthSessionAsync: browser }));
vi.mock("expo-secure-store", () => ({
  getItemAsync: async (name: string) => store.get(name) ?? null,
  setItemAsync: save,
  deleteItemAsync: remove,
}));
vi.mock("expo-crypto", () => ({
  CryptoDigestAlgorithm: { SHA256: "SHA-256" },
  CryptoEncoding: { BASE64: "base64" },
  getRandomBytesAsync: async (size: number) => randomBytes(size),
  digestStringAsync: async (_: string, text: string) =>
    createHash("sha256").update(text).digest("base64"),
}));
vi.mock("@react-native-async-storage/async-storage", () => ({
  default: {
    getItem: async () => null,
    setItem: async () => {},
    removeItem: async () => {},
  },
}));

type Control = {
  accessibilityRole?: string;
  accessibilityLabel?: string;
  accessibilityState?: { checked?: boolean };
  children?: ReactNode;
  disabled?: boolean;
  onPress?: () => void;
};
function container({ children }: Control) {
  return <div>{children}</div>;
}
function icon() {
  return null;
}
const appState = {
  currentState: "active",
  addEventListener(_: string, fn: (state: string) => void) {
    states.add(fn);
    return { remove: () => states.delete(fn) };
  },
};
const initialLink = vi.fn();
vi.mock("react-native", () => ({
  AppState: appState,
  BackHandler: { addEventListener: () => ({ remove() {} }) },
  Linking: {
    getInitialURL: initialLink,
    addEventListener(_: string, fn: (event: { url: string }) => void) {
      links.add(fn);
      return { remove: () => links.delete(fn) };
    },
  },
  useColorScheme: () => "light",
  Modal: container,
  View: container,
  Text: container,
  ScrollView: container,
  ActivityIndicator: ({ accessibilityLabel }: Control) => (
    <div role="status">{accessibilityLabel}</div>
  ),
  Pressable: (p: Control) => (
    <button
      role={p.accessibilityRole}
      disabled={p.disabled}
      aria-label={p.accessibilityLabel}
      aria-checked={p.accessibilityState?.checked}
      onClick={p.onPress}
    >
      {p.children}
    </button>
  ),
}));
vi.mock("react-native-safe-area-context", () => ({
  SafeAreaView: container,
  SafeAreaProvider: container,
  useSafeAreaInsets: () => ({ top: 0, bottom: 0, left: 0, right: 0 }),
}));
vi.mock("expo-status-bar", () => ({ StatusBar: icon }));
vi.mock("react-native-gesture-handler", () => ({}));
vi.mock("lucide-react-native", () => ({
  Fuel: icon,
  Check: icon,
  ChartColumn: icon,
  Layers: icon,
  LocateFixed: icon,
  ChevronDown: icon,
  MapPin: icon,
  RefreshCw: icon,
  SlidersHorizontal: icon,
  Undo2: icon,
  X: icon,
  ClockAlert: icon,
  LogOut: icon,
  Map: icon,
  Moon: icon,
  Grid3x3: icon,
  Contrast: icon,
  Satellite: icon,
  Smartphone: icon,
  ChevronRight: icon,
  ChevronUp: icon,
  ArrowLeft: icon,
  BatteryMedium: icon,
  CarFront: icon,
  Gauge: icon,
  MapPinOff: icon,
  TriangleAlert: icon,
  Unlink: icon,
}));
const permission = vi.fn(async () => ({ granted: true }));
// Expo는 중단과 화면 해제로 같은 구독을 두 번 해제해도 한 번만 제거한다.
const watches = new Set<symbol>();
const watch = vi.fn(async () => {
  const id = Symbol();
  watches.add(id);
  return { remove: () => watches.delete(id) };
});
vi.mock("expo-location", () => ({
  Accuracy: { High: 1 },
  getForegroundPermissionsAsync: permission,
  hasServicesEnabledAsync: async () => true,
  getLastKnownPositionAsync: async () => null,
  getCurrentPositionAsync: async () => null,
  watchPositionAsync: watch,
}));
vi.mock("../src/Map", () => ({ MapCanvas: () => <div data-testid="map" /> }));
vi.mock("../src/Board", () => ({ Board: icon, useRanking: () => ({}) }));
vi.mock("../src/Filters", () => ({}));
vi.mock("../src/Station", () => ({
  Station: ({ id }: { id: number }) => <div>지점 {id}</div>,
}));
vi.mock("../src/ViewportStats", () => ({}));
vi.mock("../src/Statistics", () => ({}));

const empty = (status: number) => new Response(null, { status });
let session: string | undefined;
let challenge: string;
let remembered: boolean;
let code: string | undefined;
let next = 0;
let fail: "session" | "places" | "logout" | undefined;
const calls: string[] = [];
const webStart = ["native-start", "start"];

// 순서대로 응답을 나열하지 않고, 발급한 일회용 코드·S256·세션이 맞을 때만 다음 단계로 간다.
async function endpoint(url: string, init: RequestInit) {
  // 허용하지 않은 계정의 내 차. 화면에 흔적이 없다.
  if (url === car) return empty(404);
  const path = url.startsWith(auth)
    ? url.slice(auth.length)
    : url.startsWith(places + "?")
      ? "places"
      : "unknown";
  calls.push(path);
  const body = init.body && JSON.parse(String(init.body));
  const header = new Headers(init.headers).get("authorization");
  if (path === "native-start") {
    if (!nativeSupported) return empty(404);
    if (typeof body.remember_me !== "boolean") return empty(400);
    remembered = body.remember_me;
    nonce = randomBytes(32).toString("base64url");
    return Response.json({ client_id: clientId, nonce });
  }
  if (path === "start") {
    if (
      !/^[A-Za-z0-9_-]{43}$/.test(body.code_challenge) ||
      typeof body.remember_me !== "boolean"
    )
      return empty(400);
    challenge = body.code_challenge;
    remembered = body.remember_me;
    return Response.json({ authorize_url: google });
  }
  if (path === "native-exchange") {
    if (!idToken || !nonce || body.id_token !== idToken || body.nonce !== nonce)
      return empty(400);
    nonce = idToken = undefined;
  } else if (path === "exchange") {
    if (
      !code ||
      body.code !== code ||
      createHash("sha256").update(body.code_verifier).digest("base64url") !==
        challenge
    )
      return empty(400);
    code = undefined;
  }
  if (path === "exchange" || path === "native-exchange") {
    session = "synthetic-session-" + ++next;
    return Response.json({
      authenticated: true,
      remember_me: remembered,
      token: session,
    });
  }
  if (!session || header !== "Bearer " + session) return empty(401);
  if (path === fail) return empty(path === "places" ? 401 : 503);
  if (path === "session")
    return Response.json({ authenticated: true, remember_me: remembered });
  if (path === "logout") {
    session = undefined;
    return empty(204);
  }
  if (path === "places") return Response.json({ items: [], total: 0 });
  return empty(404);
}

function state(value: string) {
  appState.currentState = value;
  for (const listener of [...states]) listener(value);
}
function finish(url: string) {
  for (const listener of links) listener({ url });
  state("active");
  return { type: "success", url };
}
beforeEach(() => {
  vi.resetAllMocks();
  vi.stubGlobal("fetch", network);
  store.clear();
  calls.length = 0;
  code = session = fail = nonce = idToken = undefined;
  nativeSupported = false;
  nativeModule.mockReturnValue({ signIn, clear });
  signIn.mockImplementation(async (client, value) => {
    if (!nonce || client !== clientId || value !== nonce) throw Error();
    idToken = randomBytes(48).toString("base64url");
    return idToken;
  });
  appState.currentState = "active";
  initialLink.mockResolvedValue(null);
  send.mockImplementation(endpoint);
  browser.mockImplementation(async () => {
    state("background");
    code = String(++next).padStart(43, "c");
    return finish(callback + "?map_code=" + code);
  });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  expect(network).not.toHaveBeenCalled();
  expect(states.size + links.size).toBe(0);
  expect(watches.size).toBe(0);
  for (const args of browser.mock.calls)
    expect(args).toEqual([google, callback]);
  for (const [url, init] of send.mock.calls) {
    expect(init).toMatchObject({ credentials: "omit", redirect: "error" });
    const headers = new Headers(init.headers);
    expect(headers.has("cookie") || headers.has("origin")).toBe(false);
    const read =
      url === auth + "session" || url === car || url.startsWith(places + "?");
    expect(init.method).toBe(read ? "GET" : "POST");
    expect(headers.has("authorization")).toBe(read || url === auth + "logout");
  }
  expect(calls).not.toContain("unknown");
  expect(document.cookie).toBe("");
});

async function launch() {
  cleanup();
  vi.resetModules();
  const { default: App } = await import("../src/App");
  render(<App />);
}
const press = async (name: string) =>
  fireEvent.click(await screen.findByRole("button", { name }));
async function guest() {
  await screen.findByRole("button", { name: login });
  expect(screen.queryByTestId("map")).toBeNull();
  expect(screen.queryByRole("button", { name: "로그아웃" })).toBeNull();
}
async function home() {
  await screen.findByText(/범위 내 주유소 없음/);
  expect(screen.getByTestId("map")).toBeTruthy();
  expect(screen.queryByText(login)).toBeNull();
}

async function logout() {
  await press("로그아웃");
  expect(screen.getByText("유가 지도에서 로그아웃할까요?")).toBeTruthy();
  await press("취소");
  expect(screen.queryByText("유가 지도에서 로그아웃할까요?")).toBeNull();
  expect(screen.getByTestId("map")).toBeTruthy();
  expect(calls.at(-1)).not.toBe("logout");
  await press("로그아웃");
  // 지도 위 단추 다음에 확인 창의 단추가 온다.
  const buttons = screen.getAllByRole("button", { name: "로그아웃" });
  expect(buttons).toHaveLength(2);
  fireEvent.click(buttons[1]);
}

it("네이티브 로그인 뒤 앱 세션만 복원하고 로그아웃 시 기기 계정 선택을 초기화한다", async () => {
  nativeSupported = true;
  await launch();
  await guest();
  await press(login);
  await home();
  expect(calls).toEqual(["native-start", "native-exchange", "places"]);
  expect(nativeModule).toHaveBeenCalledWith("KTGoogleSignIn");
  expect(signIn).toHaveBeenCalledOnce();
  expect(store.get(key)).toBe(session);
  expect(remembered).toBe(true);
  await launch();
  await home();
  expect(calls.slice(3)).toEqual(["session", "places"]);
  expect(signIn).toHaveBeenCalledOnce();
  await logout();
  await guest();
  expect(clear).toHaveBeenCalledOnce();
  expect(session).toBeUndefined();
  expect(store.size).toBe(0);
  expect(browser).not.toHaveBeenCalled();
});

it("계정 선택 취소 뒤 자동으로 브라우저를 열지 않고 직접 재시도하면 유지 해제를 지킨다", async () => {
  nativeSupported = true;
  signIn.mockRejectedValueOnce({ code: "CANCELLED" });
  await launch();
  await guest();
  await press(login);
  await screen.findByText("로그인이 취소되었습니다.");
  await guest();
  expect(calls).toEqual(["native-start"]);
  expect(permission).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("checkbox"));
  await press(login);
  await home();
  expect(remembered).toBe(false);
  expect(save).not.toHaveBeenCalled();
  expect(browser).not.toHaveBeenCalled();
  await logout();
  await guest();
  expect(clear).toHaveBeenCalledOnce();
});

it("네이티브 모듈이 없는 앱에서는 브라우저 PKCE로 로그인하고 로그아웃한다", async () => {
  nativeSupported = true;
  nativeModule.mockReturnValue(null);
  await launch();
  await press(login);
  await home();
  expect(calls).toEqual([...webStart, "exchange", "places"]);
  expect(browser).toHaveBeenCalledOnce();
  expect(signIn).not.toHaveBeenCalled();
  await logout();
  await guest();
  expect(clear).not.toHaveBeenCalled();
});

it("기본 유지로 로그인하고 재기동 후 서버 확인을 거쳐 로그아웃한다", async () => {
  await launch();
  await guest();
  expect(screen.getByRole("checkbox", { checked: true })).toBeTruthy();
  expect(calls).toEqual([]);
  expect(permission).not.toHaveBeenCalled();
  await press(login);
  await home();
  expect(calls).toEqual([...webStart, "exchange", "places"]);
  expect(remembered).toBe(true);
  expect(store.get(key)).toBe(session);
  expect(watches.size).toBe(1);
  await launch();
  await home();
  expect(calls.slice(4)).toEqual(["session", "places"]);
  expect(browser).toHaveBeenCalledOnce();
  await logout();
  await guest();
  expect(session).toBeUndefined();
  expect(watches.size).toBe(0);
  expect(store.size).toBe(0);
  await launch();
  await guest();
  expect(calls.at(-1)).toBe("logout");
});

it("유지 해제 시 다른 앱에 다녀와도 로그인을 다시 묻지 않고 재기동 시 로그인으로 돌아간다", async () => {
  await launch();
  await guest();
  fireEvent.click(screen.getByRole("checkbox", { checked: true }));
  expect(screen.getByRole("checkbox", { checked: false })).toBeTruthy();
  await press(login);
  await home();
  expect(remembered).toBe(false);
  expect(save).not.toHaveBeenCalled();
  const map = screen.getByTestId("map");
  await act(async () => state("background"));
  expect(screen.getByTestId("map")).toBe(map);
  await act(async () => state("active"));
  expect(screen.getByTestId("map")).toBe(map);
  expect(screen.queryByText("로그인 확인 중")).toBeNull();
  expect(watches.size).toBe(1);
  expect(calls).toEqual([...webStart, "exchange", "places"]);
  await launch();
  await guest();
  expect(calls).toHaveLength(4);
  expect(browser).toHaveBeenCalledOnce();
  expect(store.size).toBe(0);
});

it("브라우저 거절·취소 후에도 원래 지점 링크를 지키고 교환이 끝난 뒤에만 지점을 연다", async () => {
  initialLink.mockResolvedValue(shared);
  await launch();
  await guest();
  browser.mockImplementationOnce(async () =>
    finish(callback + "?map_error=denied"),
  );
  await press(login);
  await screen.findByText("로그인이 취소되었습니다.");
  await guest();
  browser.mockResolvedValueOnce({ type: "cancel" });
  await press(login);
  await guest();
  expect(screen.queryByText("지점 101")).toBeNull();
  expect(calls).toEqual([...webStart, ...webStart]);
  expect(store.size).toBe(0);
  await press(login);
  await home();
  expect(screen.getByText("지점 101")).toBeTruthy();
  expect(calls).toEqual([
    ...webStart,
    ...webStart,
    ...webStart,
    "exchange",
    "places",
  ]);
  const query = new URL(send.mock.lastCall![0]).searchParams;
  expect(query.get("product_codes")).toBe("D047");
  expect(query.get("center_lon")).toBe("127.00000");
});

it("잘못된 콜백과 사용한 코드의 재교환은 지도나 자동 재로그인으로 이어지지 않는다", async () => {
  await launch();
  browser.mockResolvedValueOnce({
    type: "success",
    url: callback + "?map_code=a&map_code=b",
  });
  await press(login);
  await guest();
  expect(calls).toEqual(webStart);
  await press(login);
  await home();
  const used = JSON.parse(
    send.mock.calls.find(([url]) => url === auth + "exchange")![1].body,
  ).code;
  await logout();
  await guest();
  browser.mockImplementationOnce(async () =>
    finish(callback + "?map_code=" + used),
  );
  await press(login);
  await screen.findByText(/Google 로그인에 실패했습니다/);
  await guest();
  expect(calls.slice(-4)).toEqual(["logout", ...webStart, "exchange"]);
  expect(store.size).toBe(0);
  expect(session).toBeUndefined();
  expect(browser).toHaveBeenCalledTimes(3);
});

/** 다른 앱에 `seconds`초 다녀온다. */
async function away(seconds: number, meanwhile = () => {}) {
  await act(async () => state("background"));
  meanwhile();
  vi.setSystemTime(Date.now() + seconds * 1000);
  await act(async () => state("active"));
}

it("복귀 뒤의 재조회와 첫 조회가 401이면 저장값을 지우고 다른 로그인으로만 다시 연다", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  await launch();
  await press(login);
  await home();
  const first = session;
  await away(60, () => (session = undefined));
  await screen.findByText(/로그인이 만료되었습니다/);
  await guest();
  expect(watches.size).toBe(0);
  expect(calls.at(-1)).toBe("places");
  expect(calls).not.toContain("session");
  expect(store.size).toBe(0);
  fail = "places";
  await press(login);
  await guest();
  expect(calls.slice(-3)).toEqual(["start", "exchange", "places"]);
  expect(store.size).toBe(0);
  expect(remove).toHaveBeenCalledTimes(2);
  fail = undefined;
  await press(login);
  await home();
  expect(session).not.toBe(first);
  expect(store.get(key)).toBe(session);
});

it("돌아오면 오래된 자료만 한 번 다시 읽고, 그동안과 실패한 뒤에도 보던 값을 둔다", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  await launch();
  await press(login);
  await home();
  const map = screen.getByTestId("map");
  const places = () => calls.filter((call) => call === "places").length;
  // 방금 읽은 값은 다시 묻지 않는다.
  await away(10);
  expect(places()).toBe(1);
  const gate = Promise.withResolvers<void>();
  send.mockImplementationOnce(async (url, init) => {
    await gate.promise;
    return endpoint(url, init);
  });
  const sent = send.mock.calls.length;
  await away(60);
  expect(screen.getByText(/범위 내 주유소 없음|가격 조회 중/)).toBeTruthy();
  // 답을 기다리는 동안 빠르게 오가도 요청을 겹치지 않는다.
  for (let again = 4; again--; ) await away(1);
  expect(send).toHaveBeenCalledTimes(sent + 1);
  await act(async () => gate.resolve());
  await home();
  expect(places()).toBe(2);
  // 서버가 답하지 못하면 보던 화면을 두고 다시 부르는 단추를 보인다.
  send.mockImplementationOnce(async () => empty(400));
  await away(60);
  await screen.findByRole("button", { name: "지도를 다시 불러오기" });
  expect(screen.getByTestId("map")).toBe(map);
  await press("지도를 다시 불러오기");
  await vi.waitFor(() =>
    expect(
      screen.queryByRole("button", { name: "지도를 다시 불러오기" }),
    ).toBeNull(),
  );
  expect(screen.getByTestId("map")).toBe(map);
  expect(store.get(key)).toBe(session);
  expect(calls).not.toContain("session");
});

it.each([200, 401])("다시 읽는 동안 로그아웃하면 늦게 온 %s 답이 아무것도 되살리지 않는다", async (status) => {
  vi.useFakeTimers({ toFake: ["Date"] });
  await launch();
  await press(login);
  await home();
  const gate = Promise.withResolvers<void>();
  send.mockImplementationOnce(async () => {
    await gate.promise;
    return status === 200
      ? Response.json({ items: [], total: 0 })
      : empty(status);
  });
  await away(60);
  await logout();
  await guest();
  await press(login);
  await home();
  const now = session;
  await act(async () => gate.resolve());
  await home();
  expect(session).toBe(now);
  expect(store.get(key)).toBe(now);
  expect(remove).toHaveBeenCalledOnce();
});

it("저장 실패 시 발급 세션을 폐기하고 기기 삭제에 성공할 때까지 새 로그인을 차단한다", async () => {
  await launch();
  save.mockRejectedValueOnce(Error());
  remove.mockRejectedValueOnce(Error());
  await press(login);
  await screen.findByText(/저장된 로그인을 삭제하지 못했습니다/);
  expect(screen.queryByText(login)).toBeNull();
  expect(screen.queryByTestId("map")).toBeNull();
  expect(calls).toEqual([...webStart, "exchange", "logout"]);
  expect(session).toBeUndefined();
  await press("다시 삭제");
  await guest();
  expect(remove).toHaveBeenCalledTimes(2);
  await press(login);
  await home();
});

it("서버 로그아웃 오류를 알리고 앱 재기동 후에도 기기 세션을 복원하지 않는다", async () => {
  await launch();
  await press(login);
  await home();
  fail = "logout";
  await logout();
  await screen.findByText(/서버의 세션 종료는 확인하지 못했습니다/);
  await guest();
  expect(store.size).toBe(0);
  expect(session).toBeDefined();
  await launch();
  await guest();
  expect(calls).toEqual([...webStart, "exchange", "places", "logout"]);
});

it("기기 세션을 읽어도 확인 응답이 오기 전에는 지도·위치 조회와 재로그인을 열지 않는다", async () => {
  session = "synthetic-saved";
  remembered = true;
  store.set(key, session);
  const gate = Promise.withResolvers<void>();
  send.mockImplementationOnce(async (url, init) => {
    await gate.promise;
    return endpoint(url, init);
  });
  await launch();
  await screen.findByText("로그인 확인 중");
  expect(send).toHaveBeenCalledOnce();
  expect(send.mock.calls[0][0]).toBe(auth + "session");
  expect(screen.queryByTestId("map")).toBeNull();
  expect(screen.queryByText(login)).toBeNull();
  expect(permission).not.toHaveBeenCalled();
  gate.resolve();
  await home();
  expect(calls).toEqual(["session", "places"]);
  expect(browser).not.toHaveBeenCalled();
  expect(watches.size).toBe(1);
  await logout();
  await guest();
  expect(watches.size).toBe(0);
});

it("브라우저에서 돌아와도 교환 응답 전에는 잠그고 유지 해제 상태에서도 서버 로그아웃한다", async () => {
  await launch();
  await guest();
  fireEvent.click(screen.getByRole("checkbox"));
  const gate = Promise.withResolvers<void>();
  send
    .mockImplementationOnce(endpoint)
    .mockImplementationOnce(endpoint)
    .mockImplementationOnce(async (url, init) => {
      await gate.promise;
      return endpoint(url, init);
    });
  await press(login);
  await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(3));
  expect(send.mock.calls[2][0]).toBe(auth + "exchange");
  expect(screen.getByText("로그인 확인 중")).toBeTruthy();
  expect(screen.queryByTestId("map")).toBeNull();
  expect(permission).not.toHaveBeenCalled();
  gate.resolve();
  await home();
  expect(remembered).toBe(false);
  await logout();
  await guest();
  expect(calls).toEqual([...webStart, "exchange", "places", "logout"]);
  expect(session).toBeUndefined();
  expect(save).not.toHaveBeenCalled();
  expect(remove).not.toHaveBeenCalled();
});
