import { NextRequest } from "next/server";
import { afterEach, expect, it, vi } from "vitest";
import { GET } from "./route";

function call(path: string, query = "") {
  const request = new NextRequest("https://ev.digitie.mywire.org/api/public/ev/" + path + query, {
    headers: { cookie: "__Host-kt-ev=example-fixture-session-123; admin=test", authorization: "test", "x-transport-places-lane": "test" },
  });
  return GET(request, { params: Promise.resolve({ path: path.split("/") }) });
}

afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs(); });

it("허용된 조회만 게이트웨이로 보내며 다른 쿠키·내부 증명·응답 헤더를 중계하지 않는다", async () => {
  vi.stubEnv("TRANSPORT_UI_MODE", "ev");
  vi.stubEnv("BACKEND_INTERNAL_URL", "http://127.0.0.1:12309");
  const fetcher = vi.fn().mockResolvedValue(Response.json({ items: [] }, { headers: { "set-cookie": "private" } }));
  vi.stubGlobal("fetch", fetcher);
  const query = "?generation=" + "a".repeat(64);
  const result = await call("stations/Ab_01", query);
  expect(await result.json()).toEqual({ items: [] });
  expect(result.headers.has("set-cookie")).toBe(false);
  const [url, init] = fetcher.mock.calls[0];
  expect(String(url)).toBe("http://127.0.0.1:12309/v1/transport/ev/stations/Ab_01" + query);
  expect(init).toMatchObject({ credentials: "omit", redirect: "error", cache: "no-store" });
  expect(init.headers).toEqual({ cookie: "__Host-kt-ev=example-fixture-session-123", accept: "application/json", "accept-encoding": "identity" });
});

it("관리자·유가 모드, 잘못된 경로·쿼리와 백엔드 직접 연결을 거절한다", async () => {
  const fetcher = vi.fn();
  vi.stubGlobal("fetch", fetcher);
  for (const mode of ["admin", "fuel"]) {
    vi.stubEnv("TRANSPORT_UI_MODE", mode);
    expect((await call("stations")).status).toBe(404);
  }
  vi.stubEnv("TRANSPORT_UI_MODE", "ev");
  for (const path of ["admin", "stations/..", "stations/1/x", "stations/A.B"]) expect((await call(path)).status).toBe(404);
  for (const query of ["limit=1001", "offset=-1", "q=a&q=b", "q=%00", "generation=x", "admin=true",
    "min_lat=31", "min_lon=128&max_lon=127&min_lat=32&max_lat=39"]) {
    expect((await call("stations", "?" + query)).status).toBe(422);
  }
  expect((await call("stations/A", "?limit=1")).status).toBe(422);
  vi.stubEnv("BACKEND_INTERNAL_URL", "http://127.0.0.1:12302");
  expect((await call("stations")).status).toBe(502);
  expect(fetcher).not.toHaveBeenCalled();
});

it("409·429·미게시 503을 구분하고 내부 오류의 본문을 숨긴다", async () => {
  vi.stubEnv("TRANSPORT_UI_MODE", "ev");
  vi.stubEnv("BACKEND_INTERNAL_URL", "http://127.0.0.1:12309");
  const fetcher = vi.fn();
  vi.stubGlobal("fetch", fetcher);
  for (const status of [409, 429, 503]) {
    fetcher.mockResolvedValueOnce(Response.json({ detail: "숨김", code: "EXPORT_NO_HISTORY" },
      { status, headers: { "retry-after": "60", "set-cookie": "private" } }));
    const result = await call("stations", "?q=서울&min_lon=124&max_lon=132&min_lat=32&max_lat=40&limit=1000");
    expect(result.status).toBe(status);
    expect(result.headers.has("set-cookie")).toBe(false);
    expect(await result.text()).toBe(status === 503 ? '{"code":"EXPORT_NO_HISTORY"}' : "");
    if (status === 429) expect(result.headers.get("retry-after")).toBe("60");
  }
});

it("옛 좌표 이름만 온 질의는 새 이름으로 바꿔 보내고, 섞인 질의는 거절한다", async () => {
  vi.stubEnv("TRANSPORT_UI_MODE", "ev");
  vi.stubEnv("BACKEND_INTERNAL_URL", "http://127.0.0.1:12309");
  const fetcher = vi.fn().mockImplementation(async () => Response.json({ items: [] }));
  vi.stubGlobal("fetch", fetcher);
  const old = "?min_longitude=126.9&min_latitude=37&max_longitude=127&max_latitude=38";
  const box = "?min_lon=126.9&min_lat=37&max_lon=127&max_lat=38";
  expect((await call("map", old + "&zoom=12&center_longitude=127&center_latitude=37.5")).status).toBe(200);
  expect((await call("stations", old + "&limit=10")).status).toBe(200);
  expect(fetcher.mock.calls.map(([url]) => String(url))).toEqual([
    "http://127.0.0.1:12309/v1/transport/ev/map" + box + "&zoom=12&center_lon=127&center_lat=37.5",
    "http://127.0.0.1:12309/v1/transport/ev/stations" + box + "&limit=10",
  ]);
  for (const query of [old + "&zoom=12&center_lon=127&center_lat=37.5", old + "&zoom=12&min_lon=126.9", old + "&zoom=12&min_longitude=126.9"]) {
    expect((await call("map", query)).status).toBe(422);
  }
  expect(fetcher).toHaveBeenCalledTimes(2);
});

it("지도와 검색은 정한 질의만 보내고 1분 동안 다시 쓰게 한다", async () => {
  vi.stubEnv("TRANSPORT_UI_MODE", "ev");
  vi.stubEnv("BACKEND_INTERNAL_URL", "http://127.0.0.1:12309");
  const fetcher = vi.fn().mockImplementation(async () => Response.json({ items: [] }));
  vi.stubGlobal("fetch", fetcher);
  const box = "?min_lon=126.9&min_lat=37&max_lon=127&max_lat=38";
  for (const [path, query] of [["map", box + "&zoom=12"],
    ["map", box + "&zoom=4&speed=slow%2Crapid&center_lon=127&center_lat=37.5"], ["search", "?q=%EC%8B%9C%EC%B2%AD&speed=fast"]]) {
    const result = await call(path, query);
    expect(result.status).toBe(200);
    expect(result.headers.get("cache-control")).toBe("no-store");
    expect(String(fetcher.mock.lastCall![0])).toBe("http://127.0.0.1:12309/v1/transport/ev/" + path + query);
  }
  fetcher.mockClear();
  for (const query of ["", "?zoom=7", box, box + "&zoom=3", box + "&zoom=21", box + "&zoom=7&speed=all", box + "&zoom=7&zoom=8",
    box + "&zoom=7&center_lon=127", box + "&zoom=7&q=x"]) expect((await call("map", query)).status).toBe(422);
  for (const query of ["", "?q=a", "?q=%20a%20", "?q=ab&zoom=7", "?q=ab%00", "?q=" + "a".repeat(101)]) {
    expect((await call("search", query)).status).toBe(422);
  }
  expect((await call("map/x", box + "&zoom=7")).status).toBe(404);
  expect(fetcher).not.toHaveBeenCalled();
});
