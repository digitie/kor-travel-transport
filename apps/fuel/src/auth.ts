import { fromByteArray } from "base64-js";
import * as Crypto from "expo-crypto";
import * as SecureStore from "expo-secure-store";
import * as WebBrowser from "expo-web-browser";
import { fetch as nativeFetch } from "expo/fetch";
import { z } from "zod";

const endpoint = "https://pinvi-api.digitie.mywire.org/map-auth/fuel-android/";
export const callback = "digitie-fuel://oauth";
const key = "fuel.android.session.v1";
const tokenFormat = z.string().regex(/^[A-Za-z0-9._~-]{1,1024}$/);
const verified = z.object({
  authenticated: z.literal(true),
  remember_me: z.boolean(),
});
const exchange = verified.extend({ token: tokenFormat });
type Access = { token: string; remember: boolean; controller: AbortController };
type Phase =
  "initial" | "busy" | "guest" | "ready" | "locked" | "retry" | "cleanup";
let view: { phase: Phase; message?: string } = { phase: "initial" };
let access: Access | undefined;
const listeners = new Set<() => void>();

export function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
export const snapshot = () => view;

function show(phase: Phase, message?: string) {
  view = { phase, message };
  listeners.forEach((notify) => notify());
}

const base64url = (value: string) =>
  value.replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");

async function authRequest(
  path: "start" | "exchange" | "session" | "logout",
  body?: object,
  token?: string,
) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    const response = await nativeFetch(endpoint + path, {
      method: body ? "POST" : "GET",
      headers: {
        "Cache-Control": "no-store",
        ...(body && { "Content-Type": "application/json" }),
        ...(token && { Authorization: "Bearer " + token }),
      },
      body: body && JSON.stringify(body),
      signal: controller.signal,
      credentials: "omit",
      redirect: "error",
    });
    if (response.status === 401 && token) return null;
    if (path === "logout" && response.status === 204) return null;
    if (response.status !== 200 || path === "logout") throw Error();
    const result: unknown = await response.json();
    if (!result) throw Error();
    return result;
  } finally {
    clearTimeout(timer);
  }
}

async function authorize(remember: boolean) {
  // 검증 문자열과 일회용 코드는 이 브라우저 호출 동안에만 유지한다.
  const bytes = await Crypto.getRandomBytesAsync(32);
  const verifier = base64url(fromByteArray(bytes));
  const challenge = await Crypto.digestStringAsync(
    Crypto.CryptoDigestAlgorithm.SHA256,
    verifier,
    { encoding: Crypto.CryptoEncoding.BASE64 },
  );
  const start = await authRequest("start", {
    code_challenge: base64url(challenge),
    remember_me: remember,
  });
  const { authorize_url: url } = z
    .object({ authorize_url: z.string() })
    .parse(start);
  if (
    !url.startsWith("https://accounts.google.com/") ||
    /[\s\\]/.test(url) ||
    new URL(url).origin !== "https://accounts.google.com"
  )
    throw Error();
  const result = await WebBrowser.openAuthSessionAsync(url, callback);
  if (
    result.type !== "success" ||
    result.url === callback + "?map_error=denied"
  )
    return null;
  const code =
    /^digitie-fuel:\/\/oauth\?map_code=([A-Za-z0-9._~-]{1,512})$/.exec(
      result.url,
    )?.[1];
  if (!code) throw Error();
  return exchange.parse(
    await authRequest("exchange", { code, code_verifier: verifier }),
  );
}

const expired = "로그인이 만료되었습니다. 다시 로그인해 주세요.";

// 삭제가 끝나기 전에는 새 로그인을 받지 않는다. 삭제 실패 시에도 지도는 잠근다.
export function retryCleanup() {
  if (view.phase === "cleanup") return clearSession();
}

async function clearSession(
  message?: string,
  remember = true,
  revoke?: string,
) {
  show("busy");
  // 서버 응답을 기다리는 동안 앱이 닫혀도 기기에 세션이 남지 않도록 동시에 지운다.
  const remote = revoke
    ? authRequest("logout", {}, revoke).then(
        () => true,
        () => false,
      )
    : true;
  try {
    if (remember) await SecureStore.deleteItemAsync(key);
    show(
      "guest",
      (await remote)
        ? message
        : "이 기기에서 로그아웃했습니다. 서버의 세션 종료는 확인하지 못했습니다.",
    );
  } catch {
    show("cleanup", "저장된 로그인을 삭제하지 못했습니다. 다시 시도해 주세요.");
  }
}

export async function signIn(remember: boolean) {
  if (view.phase !== "guest") return;
  show("busy");
  try {
    const result = await authorize(remember);
    if (!result) {
      show("guest", "로그인이 취소되었습니다.");
      return;
    }
    if (result.remember_me !== remember) {
      await clearSession(
        "로그인 설정을 확인하지 못했습니다.",
        false,
        result.token,
      );
      return;
    }
    if (remember) {
      try {
        await SecureStore.setItemAsync(key, result.token);
      } catch {
        await clearSession(
          "로그인을 저장하지 못했습니다. 다시 시도해 주세요.",
          true,
          result.token,
        );
        return;
      }
    }
    access = {
      token: result.token,
      remember,
      controller: new AbortController(),
    };
    show("ready");
  } catch {
    show("guest", "Google 로그인에 실패했습니다. 다시 시도해 주세요.");
  }
}

export async function verifySession() {
  if (!["initial", "locked", "retry"].includes(view.phase)) return;
  show("busy");
  try {
    const token = access?.token ?? (await SecureStore.getItemAsync(key));
    if (token === null) {
      show("guest");
      return;
    }
    if (!tokenFormat.safeParse(token).success) {
      await clearSession(expired);
      return;
    }
    const remember = access?.remember ?? true;
    const session = await authRequest("session", undefined, token);
    if (session === null || verified.parse(session).remember_me !== remember) {
      access = undefined;
      await clearSession(expired, remember);
      return;
    }
    access = { token, remember, controller: new AbortController() };
    show("ready");
  } catch {
    show("retry", "로그인 상태를 확인할 수 없습니다. 연결을 확인해 주세요.");
  }
}

export function lockSession() {
  if (view.phase !== "ready") return;
  show("locked");
  access?.controller.abort();
}

export async function signOut() {
  if (view.phase !== "ready" && view.phase !== "retry") return;
  show("busy");
  const previous = access;
  access = undefined;
  previous?.controller.abort();
  let token: string | null;
  try {
    token = previous?.token ?? (await SecureStore.getItemAsync(key));
  } catch {
    await clearSession("서버의 세션 종료는 확인하지 못했습니다.");
    return;
  }
  await clearSession(
    undefined,
    previous?.remember,
    tokenFormat.safeParse(token).data,
  );
}

export function activeSession() {
  return view.phase === "ready" ? access : undefined;
}

export async function unauthorized(session: Access) {
  if (activeSession() !== session) return;
  show("busy");
  access = undefined;
  session.controller.abort();
  await clearSession(expired, session.remember);
}
