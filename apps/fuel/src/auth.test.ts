import { fromByteArray, toByteArray } from "base64-js";
import { beforeEach, expect, it, vi } from "vitest";

const mock = vi.hoisted(() => ({
  request: vi.fn(),
  nativeStart: vi.fn(),
  module: vi.fn(),
  signIn: vi.fn(),
  clear: vi.fn(),
  open: vi.fn(),
  get: vi.fn(),
  save: vi.fn(),
  remove: vi.fn(),
}));
vi.mock("expo-modules-core", () => ({
  requireOptionalNativeModule: mock.module,
}));
vi.mock("expo/fetch", () => ({
  fetch: (url: string, init: RequestInit) =>
    url === api + "native-start"
      ? mock.nativeStart(url, init)
      : mock.request(url, init),
}));
vi.mock("expo-web-browser", () => ({ openAuthSessionAsync: mock.open }));
vi.mock("@react-native-async-storage/async-storage", () => ({
  default: { getItem: async () => null },
}));
vi.mock("expo-secure-store", () => ({
  getItemAsync: mock.get,
  setItemAsync: mock.save,
  deleteItemAsync: mock.remove,
}));
vi.mock("expo-crypto", () => ({
  CryptoDigestAlgorithm: { SHA256: "SHA-256" },
  CryptoEncoding: { BASE64: "base64" },
  // RFC 7636 부록 B
  getRandomBytesAsync: async (length: number) => {
    expect(length).toBe(32);
    return toByteArray("dBjftJeZ4CVP+mB92K27uhbUJU1p1r/wW1gFWFOEjXk=");
  },
  digestStringAsync: async (
    algorithm: string,
    value: string,
    options: { encoding: "base64" },
  ) => {
    expect(options.encoding).toBe("base64");
    const digest = await crypto.subtle.digest(
      algorithm,
      new TextEncoder().encode(value),
    );
    return fromByteArray(new Uint8Array(digest));
  },
}));

const google = "https://accounts.google.com/o/oauth2/v2/auth?test=1";
const api = "https://fuel-api.digitie.mywire.org/map-auth/fuel-android/";
const gateway = "https://fuel-api.digitie.mywire.org/v1/transport/fuel/";
const callback = "digitie-fuel://oauth";
const bearer = "synthetic-test-session";
const common = { credentials: "omit", redirect: "error" };
const decision = (remember = true) => ({
  authenticated: true,
  remember_me: remember,
});
const json = (value: unknown) => Response.json(value);
const empty = (status: number) => new Response(null, { status });
let auth: typeof import("./auth");
let data: typeof import("./api");

beforeEach(async () => {
  vi.resetModules();
  vi.resetAllMocks();
  // 기존 브라우저 경로 시험은 네이티브 시작을 지원하지 않는 서버를 사용한다.
  mock.nativeStart.mockImplementation(async () => empty(404));
  mock.module.mockReturnValue({ signIn: mock.signIn, clear: mock.clear });
  mock.get.mockResolvedValue(null);
  mock.open.mockResolvedValue({
    type: "success",
    url: callback + "?map_code=" + "c".repeat(43),
  });
  auth = await import("./auth");
  data = await import("./api");
});

async function login(remember = true) {
  await auth.verifySession();
  mock.request
    .mockResolvedValueOnce(json({ authorize_url: google }))
    .mockResolvedValueOnce(json({ ...decision(remember), token: bearer }));
  await Promise.all([auth.signIn(remember), auth.signIn(remember)]);
}

const native = { client_id: "fuel.example.test", nonce: "n".repeat(43) };
const idToken = "synthetic.google.identity";

it.each([true, false])(
  "네이티브 계정 선택과 세션 교환은 한 번만 하고 앱 세션만 보관한다 (유지 %s)",
  async (remember) => {
    await auth.verifySession();
    mock.nativeStart.mockResolvedValueOnce(json(native));
    mock.signIn.mockResolvedValueOnce(idToken);
    mock.request.mockResolvedValueOnce(
      json({ ...decision(remember), token: bearer }),
    );
    await Promise.all([auth.signIn(remember), auth.signIn(remember)]);
    expect(mock.module).toHaveBeenCalledExactlyOnceWith("KTGoogleSignIn");
    expect(mock.nativeStart).toHaveBeenCalledExactlyOnceWith(
      api + "native-start",
      expect.objectContaining({
        ...common,
        method: "POST",
        body: JSON.stringify({ remember_me: remember }),
      }),
    );
    expect(mock.signIn).toHaveBeenCalledExactlyOnceWith(
      native.client_id,
      native.nonce,
    );
    expect(mock.request).toHaveBeenCalledExactlyOnceWith(
      api + "native-exchange",
      expect.objectContaining({
        ...common,
        method: "POST",
        body: JSON.stringify({ id_token: idToken, nonce: native.nonce }),
      }),
    );
    expect(mock.open).not.toHaveBeenCalled();
    expect(auth.activeSession()?.token).toBe(bearer);
    if (remember)
      expect(mock.save).toHaveBeenCalledExactlyOnceWith(
        "fuel.android.session.v1",
        bearer,
      );
    else expect(mock.save).not.toHaveBeenCalled();
    mock.clear.mockRejectedValueOnce(Error());
    mock.request.mockResolvedValueOnce(empty(204));
    await auth.signOut();
    expect(mock.clear).toHaveBeenCalledOnce();
    expect(mock.remove).toHaveBeenCalledTimes(Number(remember));
    expect(mock.request.mock.lastCall![0]).toBe(api + "logout");
    expect(auth.snapshot()).toEqual({ phase: "guest", message: undefined });
  },
);

it("계정 초기화 중에도 서버와 저장소를 비우고 완료 전까지 다시 로그인하지 않는다", async () => {
  mock.get.mockResolvedValueOnce(bearer);
  mock.request.mockResolvedValueOnce(json(decision()));
  await auth.verifySession();
  const gate = Promise.withResolvers<void>();
  mock.clear.mockReturnValueOnce(gate.promise);
  mock.request.mockResolvedValueOnce(empty(204));
  const pending = auth.signOut();
  expect(auth.activeSession()).toBeUndefined();
  expect(mock.remove).toHaveBeenCalledOnce();
  expect(mock.request.mock.lastCall![0]).toBe(api + "logout");
  await auth.signIn(true);
  expect(mock.nativeStart).not.toHaveBeenCalled();
  gate.resolve();
  await pending;
  expect(auth.snapshot().phase).toBe("guest");
});

it.each(["CANCELLED", "FAILED", "OTHER"])(
  "계정 선택 오류 %s 후 브라우저와 토큰 교환을 열지 않는다",
  async (code) => {
    await auth.verifySession();
    mock.nativeStart.mockResolvedValueOnce(json(native));
    mock.signIn.mockRejectedValueOnce(Object.assign(Error(idToken), { code }));
    await auth.signIn(true);
    expect(auth.snapshot().phase).toBe("guest");
    expect(auth.snapshot().message).toContain(
      code === "CANCELLED" ? "취소" : "실패",
    );
    expect(auth.snapshot().message).not.toContain(idToken);
    expect(mock.open).not.toHaveBeenCalled();
    expect(mock.request).not.toHaveBeenCalled();
    expect(mock.save).not.toHaveBeenCalled();
  },
);

it("시작 실패와 교환 404는 웹 폴백 대상이 아니다", async () => {
  await auth.verifySession();
  for (const response of [
    empty(401),
    empty(503),
    json({ nonce: native.nonce }),
  ]) {
    mock.nativeStart.mockResolvedValueOnce(response);
    await auth.signIn(true);
    expect(auth.snapshot().phase).toBe("guest");
  }
  mock.nativeStart.mockRejectedValueOnce({ code: "UNAVAILABLE" });
  await auth.signIn(true);
  expect(mock.signIn).not.toHaveBeenCalled();
  mock.nativeStart.mockResolvedValueOnce(json(native));
  mock.signIn.mockResolvedValueOnce(idToken);
  mock.request.mockResolvedValueOnce(empty(404));
  await auth.signIn(true);
  expect(mock.request).toHaveBeenCalledOnce();
  expect(mock.request.mock.calls[0][0]).toBe(api + "native-exchange");
  expect(auth.snapshot().phase).toBe("guest");
  expect(mock.open).not.toHaveBeenCalled();
  expect(mock.save).not.toHaveBeenCalled();
});

it("기기에서 네이티브 인증을 지원하지 않을 때만 같은 유지 설정으로 브라우저를 연다", async () => {
  mock.nativeStart.mockResolvedValueOnce(json(native));
  mock.signIn.mockRejectedValueOnce({ code: "UNAVAILABLE" });
  await login(false);
  expect(mock.open).toHaveBeenCalledExactlyOnceWith(google, callback);
  expect(JSON.parse(mock.request.mock.calls[0][1].body).remember_me).toBe(
    false,
  );
  expect(auth.activeSession()?.remember).toBe(false);
});

it("로그인 전 지도 요청을 막고 S256 교환 결과만 기억하며 로그아웃한다", async () => {
  await expect(data.get("fuel/stations")).rejects.toMatchObject({
    status: 401,
  });
  expect(mock.request).not.toHaveBeenCalled();
  expect(mock.nativeStart).not.toHaveBeenCalled();
  await login();
  expect(mock.open).toHaveBeenCalledExactlyOnceWith(google, callback);
  expect(mock.request).toHaveBeenCalledTimes(2);
  for (const [url, init] of mock.request.mock.calls) {
    expect(init).toMatchObject({ ...common, method: "POST" });
    expect(init.headers).toEqual({
      "Cache-Control": "no-store",
      "Content-Type": "application/json",
    });
    expect([api + "start", api + "exchange"]).toContain(url);
  }
  expect(JSON.parse(mock.request.mock.calls[0][1].body)).toEqual({
    code_challenge: "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
    remember_me: true,
  });
  expect(JSON.parse(mock.request.mock.calls[1][1].body)).toEqual({
    code: "c".repeat(43),
    code_verifier: "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk",
  });
  expect(mock.save).toHaveBeenCalledExactlyOnceWith(
    "fuel.android.session.v1",
    bearer,
  );
  expect(auth.snapshot()).toEqual({ phase: "ready" });
  mock.request.mockResolvedValueOnce(empty(204));
  await auth.signOut();
  expect(mock.request).toHaveBeenLastCalledWith(
    api + "logout",
    expect.objectContaining({
      ...common,
      method: "POST",
      body: "{}",
      headers: expect.objectContaining({ Authorization: "Bearer " + bearer }),
    }),
  );
  expect(mock.remove).toHaveBeenCalledOnce();
  expect(auth.snapshot().phase).toBe("guest");
});

it("유지 해제 시 메모리에만 두고, 로그인한 뒤에는 세션을 다시 묻지 않는다", async () => {
  await login(false);
  expect(mock.save).not.toHaveBeenCalled();
  expect(JSON.parse(mock.request.mock.calls[0][1].body).remember_me).toBe(
    false,
  );
  const session = auth.activeSession();
  await auth.verifySession();
  expect(auth.activeSession()).toBe(session);
  expect(session!.controller.signal.aborted).toBe(false);
  expect(mock.request).toHaveBeenCalledTimes(2);
  expect(mock.get).toHaveBeenCalledOnce();
  mock.request.mockRejectedValueOnce(Error(bearer));
  await auth.signOut();
  expect(auth.snapshot().phase).toBe("guest");
  expect(auth.snapshot().message).not.toContain(bearer);
  expect(mock.remove).not.toHaveBeenCalled();
});

it("저장된 토큰은 서버가 확인한 후만 사용하고 만료 시 삭제한다", async () => {
  mock.get.mockResolvedValue(bearer);
  mock.request.mockResolvedValueOnce(json(decision()));
  const pending = auth.verifySession();
  expect(auth.activeSession()).toBeUndefined();
  await pending;
  expect(mock.request).toHaveBeenCalledWith(
    api + "session",
    expect.objectContaining({
      ...common,
      method: "GET",
      headers: {
        Authorization: "Bearer " + bearer,
        "Cache-Control": "no-store",
      },
    }),
  );
  expect(auth.snapshot().phase).toBe("ready");
  expect(mock.remove).not.toHaveBeenCalled();
  // 앱을 새로 켠다.
  vi.resetModules();
  auth = await import("./auth");
  mock.request.mockResolvedValueOnce(empty(401));
  await auth.verifySession();
  expect(mock.remove).toHaveBeenCalledOnce();
  expect(auth.snapshot().phase).toBe("guest");
  expect(mock.open).not.toHaveBeenCalled();
});

it("앱을 켤 때 연결이 안 되면 저장한 로그인을 두고, 다시 확인하면 이어서 쓴다", async () => {
  mock.get.mockResolvedValue(bearer);
  mock.request.mockResolvedValueOnce(empty(503));
  await auth.verifySession();
  expect(auth.snapshot().phase).toBe("retry");
  await expect(data.get("fuel/statistics")).rejects.toMatchObject({
    status: 401,
  });
  expect(mock.request).toHaveBeenCalledOnce();
  expect(mock.remove).not.toHaveBeenCalled();
  mock.request.mockResolvedValueOnce(json(decision()));
  await auth.verifySession();
  expect(auth.activeSession()?.token).toBe(bearer);
});

it.each<[string, () => Promise<unknown>]>([
  ["지도", () => data.get("features/places?limit=900")],
  ["지역 경계", () => data.get("fuel/region-boundary?sido_value=11")],
  ["최저가 목록", () => data.request("/api/public/fuel/nearby", { method: "POST", body: "{}" })],
  ["가격 이력", () => data.get("fuel/stations/101/price-history")],
  ["가격 분포", () => data.get("fuel/price-distribution?station_id=101")],
  ["통계", () => data.get("fuel/statistics")],
  ["통계 추이", () => data.get("fuel/statistics/history")],
  ["가격 갱신", () => data.refresh({ station_id: 101 })],
  ["내 차", () => data.car.read()],
  ["내 차 연결", () => data.car.connect()],
])("%s 요청이 401을 받으면 저장한 로그인을 지우고 로그인 화면으로 간다", async (_, ask) => {
  await login();
  const { signal } = auth.activeSession()!.controller;
  mock.request.mockResolvedValueOnce(empty(401));
  await expect(ask()).rejects.toMatchObject({ status: 401 });
  expect(signal.aborted).toBe(true);
  expect(mock.remove).toHaveBeenCalledOnce();
  expect(auth.snapshot()).toEqual({
    phase: "guest",
    message: "로그인이 만료되었습니다. 다시 로그인해 주세요.",
  });
});

it("저장 실패는 서버 세션을 폐기하고 삭제 실패는 재시도만 허용한다", async () => {
  mock.save.mockRejectedValueOnce(Error(bearer));
  mock.remove.mockRejectedValueOnce(Error(bearer));
  await login();
  expect(mock.request.mock.calls[2][0]).toBe(api + "logout");
  expect(auth.snapshot().phase).toBe("cleanup");
  await auth.signIn(true);
  expect(mock.open).toHaveBeenCalledOnce();
  expect(auth.activeSession()).toBeUndefined();
  await auth.retryCleanup();
  expect(auth.snapshot().phase).toBe("guest");
});

it("브라우저 위조 주소와 취소·거절·중복 또는 다른 대상의 콜백은 교환하지 않는다", async () => {
  await auth.verifySession();
  for (const url of [
    "http://accounts.google.com/",
    "https://accounts.google.com.evil.test/",
    "https://accounts.google.com@evil.test/",
    "https://accounts.google.com\\@evil.test/",
  ]) {
    mock.request.mockResolvedValueOnce(json({ authorize_url: url }));
    await auth.signIn(true);
    expect(auth.snapshot().phase).toBe("guest");
  }
  expect(mock.open).not.toHaveBeenCalled();
  for (const suffix of [
    "?map_error=denied",
    "?map_code=a&map_code=b",
    "?map_code=z#x",
    ".evil?map_code=z",
    "/other?map_code=z",
    "?map_code=",
    null,
  ]) {
    mock.request.mockResolvedValueOnce(json({ authorize_url: google }));
    mock.open.mockResolvedValueOnce(
      suffix ? { type: "success", url: callback + suffix } : { type: "cancel" },
    );
    await auth.signIn(true);
    expect(auth.snapshot().phase).toBe("guest");
  }
  expect(mock.request.mock.calls.every(([url]) => url === api + "start")).toBe(
    true,
  );
  expect(mock.save).not.toHaveBeenCalled();
});

it("토큰 누락·인증 실패·유지 설정 불일치는 통과하지 않는다", async () => {
  await auth.verifySession();
  for (const malformed of [
    decision(),
    { ...decision(false), token: bearer },
    { authenticated: false, remember_me: true, token: bearer },
    { ...decision(), token: "a\nb" },
  ]) {
    mock.request
      .mockResolvedValueOnce(json({ authorize_url: google }))
      .mockResolvedValueOnce(json(malformed));
    await auth.signIn(true);
    expect(auth.snapshot().phase).toBe("guest");
  }
  expect(mock.save).not.toHaveBeenCalled();
});

it("조회와 최저가 검색은 전용 게이트웨이에만 보내며 쿠키·Origin·사용자 헤더를 전달하지 않는다", async () => {
  await login();
  mock.request.mockClear().mockImplementation(async () => json({ items: [] }));
  await data.get("features/places?limit=900");
  await data.get("fuel/stations/101/price-history");
  await data.get("fuel/statistics/history");
  await data.request("/api/public/fuel/nearby", {
    method: "POST",
    body: "{}",
    headers: { Cookie: "ignored", Origin: "ignored", Authorization: "ignored" },
  });
  expect(mock.request.mock.calls.map(([url]) => url)).toEqual([
    gateway + "places?limit=900",
    gateway + "stations/101/price-history",
    gateway + "statistics/history",
    gateway + "nearby",
  ]);
  for (const [, init] of mock.request.mock.calls) {
    expect(init).toMatchObject(common);
    expect(init.headers).toEqual({
      Authorization: "Bearer " + bearer,
      "Cache-Control": "no-store",
      ...(init.method === "POST" && { "Content-Type": "application/json" }),
    });
  }
  for (const url of [
    "https://example.test/",
    "/api/public/fuel/../admin",
    "/api/public/fuel/places%2f..",
    "/api/public/fuel/places#fragment",
    "/api/public/fuel/nearby",
  ]) {
    await expect(data.request(url)).rejects.toThrow();
  }
  expect(mock.request).toHaveBeenCalledTimes(4);
  mock.request.mockResolvedValueOnce(
    new Response(null, { status: 503, headers: { "retry-after": "5" } }),
  );
  await expect(
    data.request("/api/public/fuel/nearby", { method: "POST", body: "{}" }),
  ).rejects.toMatchObject({ status: 503, retryAfter: 5 });
});

it("동시 401은 한 번만 로그아웃하고 이전 요청으로 다음 세션을 해제하지 않는다", async () => {
  await login();
  let finish!: (response: Response) => void;
  mock.request
    .mockReturnValueOnce(
      new Promise<Response>((resolve) => {
        finish = resolve;
      }),
    )
    .mockResolvedValueOnce(empty(401));
  const late = data.get("fuel/statistics");
  await expect(data.get("fuel/stations")).rejects.toMatchObject({
    status: 401,
  });
  expect(auth.snapshot().phase).toBe("guest");
  expect(mock.request.mock.calls[2][1].signal.aborted).toBe(true);
  await login(false);
  finish(empty(401));
  await expect(late).rejects.toMatchObject({ status: 401 });
  expect(auth.snapshot().phase).toBe("ready");
  expect(mock.remove).toHaveBeenCalledOnce();
});

it("로그인 전 도착한 지도 링크를 콜백·초기 URL이 덮지 않고 다음 링크도 처리한다", async () => {
  const { listenForLinks } = await import("./links");
  const emit = vi.fn(),
    notify = vi.fn(),
    remove = vi.fn();
  let send!: (event: { url: string }) => void;
  const dispose = listenForLinks(
    {
      addEventListener: (_, listener) => {
        send = listener;
        return { remove };
      },
      getInitialURL: async () => data.ORIGIN + "/",
    },
    emit,
    notify,
  );
  send({
    url: data.ORIGIN + "/?station=101&latitude=37.4&longitude=127&product=D047",
  });
  send({ url: callback + "?map_code=" + "c".repeat(43) });
  await login();
  expect(emit).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({
      sequence: 1,
      route: expect.objectContaining({ kind: "station", product: "D047" }),
    }),
  );
  send({ url: data.ORIGIN + "/public/fuel/statistics" });
  send({ url: callback + "?map_error=denied" });
  expect(emit).toHaveBeenLastCalledWith({
    sequence: 2,
    route: expect.objectContaining({ kind: "stats" }),
  });
  expect(notify).not.toHaveBeenCalled();
  dispose();
  expect(remove).toHaveBeenCalledOnce();
});

it("종료 후 콜백만으로 시작하면 검증 문자열을 복원하거나 자동 로그인하지 않는다", async () => {
  const { listenForLinks } = await import("./links");
  const emit = vi.fn(),
    notify = vi.fn();
  const dispose = listenForLinks(
    {
      addEventListener: () => ({ remove: vi.fn() }),
      getInitialURL: async () => callback + "?map_code=stale",
    },
    emit,
    notify,
  );
  await auth.verifySession();
  expect(emit).toHaveBeenCalledExactlyOnceWith({ sequence: 0, route: null });
  expect(mock.request).not.toHaveBeenCalled();
  expect(auth.snapshot().phase).toBe("guest");
  dispose();
});

it("권한 요청과 위치 구독은 인증 뒤에만 시작하고 로그아웃 즉시 중지한다", async () => {
  const permission = vi.fn().mockResolvedValue({ granted: true });
  const services = vi.fn().mockResolvedValue(true);
  const remove = vi.fn();
  const watch = vi.fn().mockResolvedValue({ remove });
  let resume!: (value: string) => void;
  let unmount!: () => void;
  vi.doMock("react", () => ({
    useRef: (current: unknown) => ({ current }),
    useState: () => [undefined, vi.fn()],
    useCallback: (fn: unknown) => fn,
    useEffect: (effect: () => () => void) => {
      unmount = effect();
    },
  }));
  vi.doMock("react-native", () => ({
    AppState: {
      addEventListener: (_: string, fn: typeof resume) => {
        resume = fn;
        return { remove: vi.fn() };
      },
    },
  }));
  vi.doMock("expo-location", () => ({
    getForegroundPermissionsAsync: permission,
    hasServicesEnabledAsync: services,
    getLastKnownPositionAsync: async () => null,
    getCurrentPositionAsync: async () => null,
    Accuracy: { High: 1 },
    watchPositionAsync: watch,
  }));
  try {
    const { usePosition } = await import("./usePosition");
    const move = vi.fn();
    const { locate, cancelFollow } = usePosition(true, move, {
      current: undefined,
    });
    await locate();
    resume("active");
    expect(permission).not.toHaveBeenCalled();
    expect(services).not.toHaveBeenCalled();
    expect(watch).not.toHaveBeenCalled();
    await login();
    await locate();
    expect(watch).toHaveBeenCalledOnce();
    // 지도를 옮긴 뒤 위치를 껐다 켜고 돌아오면 지도는 두고 위치만 다시 본다.
    cancelFollow();
    services.mockResolvedValueOnce(false);
    resume("active");
    await vi.waitFor(() => expect(remove).toHaveBeenCalledOnce());
    move.mockClear();
    resume("active");
    await vi.waitFor(() => expect(watch).toHaveBeenCalledTimes(2));
    expect(move).not.toHaveBeenCalled();
    remove.mockClear();
    permission.mockClear();
    services.mockClear();
    mock.request.mockResolvedValueOnce(empty(204));
    const pending = auth.signOut();
    expect(remove).toHaveBeenCalledOnce();
    await pending;
    resume("active");
    await locate();
    expect(permission).not.toHaveBeenCalled();
    expect(services).not.toHaveBeenCalled();
    unmount();
  } finally {
    vi.doUnmock("react");
    vi.doUnmock("react-native");
    vi.doUnmock("expo-location");
  }
});

it("지점·범위 수동 갱신은 고정 웹 BFF에만 Origin과 Android Bearer를 보낸다", async () => {
  await expect(data.refresh({ station_id: 101 })).rejects.toMatchObject({
    status: 401,
  });
  expect(mock.request).not.toHaveBeenCalled();
  await login();
  mock.request.mockClear();
  const result = { results: [{ station_id: 101, status: "updated" }] };
  const origin = "https://fuel.digitie.mywire.org";
  for (const target of [
    { station_id: 101 },
    {
      viewport: {
        min_longitude: 127,
        max_longitude: 127.01,
        min_latitude: 37,
        max_latitude: 37.01,
        product_codes: ["B027"],
      },
    },
  ]) {
    mock.request.mockResolvedValueOnce(json(result));
    await expect(data.refresh(target)).resolves.toEqual(result);
    expect(mock.request).toHaveBeenLastCalledWith(
      origin + "/api/public/fuel/refresh",
      expect.objectContaining({
        ...common,
        method: "POST",
        body: JSON.stringify(target),
        headers: {
          "Cache-Control": "no-store",
          "Content-Type": "application/json",
          Origin: origin,
          Authorization: "Bearer " + bearer,
        },
      }),
    );
  }
  expect(mock.request).toHaveBeenCalledTimes(2);
});

it("갱신의 다른 주소·쿼리·메서드를 차단하며 갱신 중 401에도 로그인으로 복귀한다", async () => {
  await login(false);
  mock.request.mockClear();
  const path = "/api/public/fuel/refresh";
  for (const url of [
    "https://example.test" + path,
    data.ORIGIN + path,
    "//example.test" + path,
    path + "/",
    path + "?next=evil",
    path + "#extra",
    path + "/../places",
    path + "%2f",
  ]) {
    await expect(
      data.request(url, { method: "POST", body: "{}" }),
    ).rejects.toThrow();
  }
  await expect(data.request(path)).rejects.toThrow();
  await expect(
    data.request(path, { method: "PUT", body: "{}" }),
  ).rejects.toThrow();
  expect(mock.request).not.toHaveBeenCalled();
  mock.request.mockResolvedValueOnce(empty(401));
  await expect(data.refresh({ station_id: 101 })).rejects.toMatchObject({
    status: 401,
  });
  expect(auth.snapshot().phase).toBe("guest");
  expect(mock.request).toHaveBeenCalledOnce();
});
