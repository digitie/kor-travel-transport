// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { endLogin, finishLogin, returnPath } from "./map-session-client";

afterEach(() => {
  vi.unstubAllGlobals();
  history.replaceState(null, "", "/");
  sessionStorage.clear();
});

it("다른 서비스·외부 경로·관리 경로로 돌아갈 수 없다", () => {
  expect(returnPath("fuel", "/statistics?product=B027")).toBe("/statistics?product=B027");
  for (const bad of ["/admin", "/public/ev", "//external.test", "/\\external.test/"]) expect(returnPath("fuel",bad)).toBe("/");
});

it("콜백은 이 탭에서 시작한 요청만 교환하고 URL과 일회용 정보를 지운다", async () => {
  const request = vi.fn().mockImplementation((url: string) => url.endsWith("/logout")
    ? new Response(null, { status: 204 }) : Response.json({ authenticated: true, remember_me: true }));
  vi.stubGlobal("fetch", request);
  history.replaceState(null,"","/#map_code=" + "c".repeat(43));
  expect(await finishLogin("ev")).toBe(false);
  expect(request).not.toHaveBeenCalled();
  sessionStorage.setItem("kt-map-login-ev", JSON.stringify({saved:Date.now(),verifier:"a".repeat(43),target:"/"}));
  history.replaceState(null,"","/#map_code=" + "c".repeat(43));
  expect(await finishLogin("ev")).toBe(true);
  expect(request.mock.calls.map(c => c[0])).toEqual(["/map-auth/ev/exchange","/map-auth/ev/session"]);
  expect(location.hash).toBe("");
  expect(sessionStorage.length).toBe(0);
  expect(localStorage.length).toBe(0);
  await endLogin("ev");
  expect(request.mock.calls.at(-1)?.[0]).toBe("/map-auth/ev/logout");
});

it("로그인을 마치지 못하면 열려던 주소만 되살리고 다른 곳으로는 보내지 않는다", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status: 401 })));
  const finish = async (target: string, hash: string) => {
    sessionStorage.setItem("kt-map-login-ev", JSON.stringify({ saved: Date.now(), verifier: "a".repeat(43), target }));
    history.replaceState(null, "", "/#" + hash);
    const result = await finishLogin("ev").catch(() => "error");
    return [result === true, location.pathname + location.search + location.hash];
  };
  expect(await finish("/?station=A01", "map_error=denied")).toEqual([false, "/?station=A01"]);
  expect(await finish("/?station=A01", "map_code=" + "c".repeat(43))).toEqual([false, "/?station=A01"]);
  for (const bad of ["//external.test/", "/admin", "http://["]) expect(await finish(bad, "map_error=denied")).toEqual([false, "/"]);
});
