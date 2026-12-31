import { createMapAuthClient, createWebProof } from "@kor-travel/ui/login-client";

export type MapClient = "ev" | "fuel";
export const expired = "map-session-expired";
export function checkMapSession(response: Pick<Response, "status">) {
  if (response.status === 401 && typeof window !== "undefined" && typeof window.dispatchEvent === "function") window.dispatchEvent(new Event(expired));
}

export async function beginLogin(client: MapClient, remember: boolean) {
  const { verifier, challenge } = await createWebProof();
  const target = await createMapAuthClient(client).start(challenge, remember);
  sessionStorage.setItem("kt-map-login-" + client, JSON.stringify({
    verifier, saved: Date.now(), target: location.pathname + location.search,
  }));
  location.assign(target);
}

export function returnPath(client: MapClient, raw: string) {
  const url = new URL(raw, location.origin);
  const paths = client === "fuel" ? ["/", "/statistics", "/public/fuel", "/public/fuel/statistics"] : ["/", "/public/ev"];
  return url.origin === location.origin && paths.includes(url.pathname) ? url.pathname + url.search : "/";
}

export async function signedIn(client: MapClient) {
  return (await createMapAuthClient(client).session())?.authenticated === true;
}

type SavedLogin = { saved: number; verifier: string; target: string };

/** 이 탭에서 시작한 로그인 정보를 한 번만 꺼낸다. */
function takeLogin(client: MapClient): SavedLogin | null {
  const key = "kt-map-login-" + client;
  const value = sessionStorage.getItem(key);
  sessionStorage.removeItem(key);
  if (!value) return null;
  try {
    const login = JSON.parse(value) as Partial<SavedLogin> | null;
    return typeof login?.saved === "number" && typeof login.verifier === "string" && typeof login.target === "string" ? login as SavedLogin : null;
  } catch {
    return null;
  }
}

/** 로그인을 마치지 못하면 열려던 주소의 로그인 화면에 둔다. 다시 로그인하면 그 화면이 열린다. */
function restoreTarget(client: MapClient, target: string) {
  let path = "/";
  try { path = returnPath(client, target); } catch { /* 주소가 아니면 첫 화면에 둔다. */ }
  if (path.split("?")[0] === location.pathname) history.replaceState(history.state, "", path);
  else location.replace(path);
}

export async function finishLogin(client: MapClient) {
  const params = new URLSearchParams(location.hash.slice(1));
  if (!params.has("map_code") && !params.has("map_error")) return signedIn(client);
  history.replaceState(history.state, "", location.pathname + location.search);
  const login = takeLogin(client);
  if (!login) return false;
  const { saved, verifier, target } = login;
  let done = false;
  try {
    if (params.has("map_error") || params.getAll("map_code").length !== 1) return false;
    if (!Number.isFinite(saved) || Date.now() - saved > 600000 || !/^[\w-]{43}$/.test(verifier)) return false;
    const result = await createMapAuthClient(client).exchange(params.get("map_code")!, verifier);
    if (result?.authenticated !== true || !await signedIn(client)) return false;
    done = true;
  } finally {
    if (!done) restoreTarget(client, target);
  }
  const path = returnPath(client, target);
  if (path !== location.pathname + location.search) {
    location.replace(path);
    return false;
  }
  return true;
}

export async function endLogin(client: MapClient) {
  await createMapAuthClient(client).logout();
  const channel = typeof BroadcastChannel === "function" ? new BroadcastChannel("kt-map-" + client) : null;
  channel?.postMessage("logout");
  channel?.close();
}
