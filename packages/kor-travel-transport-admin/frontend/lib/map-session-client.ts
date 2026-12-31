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

export async function finishLogin(client: MapClient) {
  const params = new URLSearchParams(location.hash.slice(1));
  if (!params.has("map_code") && !params.has("map_error")) return signedIn(client);
  history.replaceState(history.state, "", location.pathname + location.search);
  const key = "kt-map-login-" + client;
  const value = sessionStorage.getItem(key);
  sessionStorage.removeItem(key);
  if (!value || params.has("map_error") || params.getAll("map_code").length !== 1) return false;
  let savedLogin: unknown;
  try {
    savedLogin = JSON.parse(value);
  } catch {
    return false;
  }
  if (!savedLogin || typeof savedLogin !== "object" ||
      !("saved" in savedLogin) || typeof savedLogin.saved !== "number" ||
      !("verifier" in savedLogin) || typeof savedLogin.verifier !== "string" ||
      !("target" in savedLogin) || typeof savedLogin.target !== "string") return false;
  const { saved, verifier, target } = savedLogin;
  if (!Number.isFinite(saved) || Date.now() - saved > 600000 || !/^[\w-]{43}$/.test(verifier)) return false;
  const result = await createMapAuthClient(client).exchange(params.get("map_code")!, verifier);
  if (result?.authenticated !== true || !await signedIn(client)) return false;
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
