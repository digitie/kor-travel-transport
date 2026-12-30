export type MapClient = "ev" | "fuel";
export const expired = "map-session-expired";
export function checkMapSession(response: Pick<Response, "status">) {
  if (response.status === 401 && typeof window !== "undefined" && typeof window.dispatchEvent === "function") window.dispatchEvent(new Event(expired));
}

function base64url(bytes: Uint8Array) {
  return btoa(String.fromCharCode(...bytes)).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
}

async function request(client: MapClient, action: string, data?: object) {
  const response = await fetch("/map-auth/" + client + "/" + action, {
    method: data ? "POST" : "GET", cache: "no-store", credentials: "same-origin", redirect: "error",
    headers: data ? { "content-type": "application/json" } : undefined,
    body: data ? JSON.stringify(data) : undefined, signal: AbortSignal.timeout(12000),
  });
  if (response.status === 401 && action === "session") return null;
  if (!response.ok) throw new Error("인증 요청 실패");
  return response.status === 204 ? null : response.json();
}

export async function beginLogin(client: MapClient, remember: boolean) {
  const verifier = base64url(crypto.getRandomValues(new Uint8Array(32)));
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  const start = await request(client, "start", { remember_me: remember, code_challenge: base64url(new Uint8Array(digest)) });
  const target = new URL(start.authorize_url);
  if (target.origin !== "https://accounts.google.com" || target.username || target.password) throw new Error("인증 주소 오류");
  sessionStorage.setItem("kt-map-login-" + client, JSON.stringify({
    verifier, saved: Date.now(), target: location.pathname + location.search,
  }));
  location.assign(target.href);
}

export function returnPath(client: MapClient, raw: string) {
  const url = new URL(raw, location.origin);
  const paths = client === "fuel" ? ["/", "/statistics", "/public/fuel", "/public/fuel/statistics"] : ["/", "/public/ev"];
  return url.origin === location.origin && paths.includes(url.pathname) ? url.pathname + url.search : "/";
}

export async function signedIn(client: MapClient) {
  return (await request(client, "session"))?.authenticated === true;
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
  const result = await request(client, "exchange", { code: params.get("map_code"), code_verifier: verifier });
  if (result?.authenticated !== true || !await signedIn(client)) return false;
  const path = returnPath(client, target);
  if (path !== location.pathname + location.search) {
    location.replace(path);
    return false;
  }
  return true;
}

export async function endLogin(client: MapClient) {
  await request(client, "logout", {});
  const channel = typeof BroadcastChannel === "function" ? new BroadcastChannel("kt-map-" + client) : null;
  channel?.postMessage("logout");
  channel?.close();
}
