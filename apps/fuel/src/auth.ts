import {
  createMapAuthClient,
  signInAndroidGoogle,
  type AndroidGoogleBridge,
} from "@kor-travel/ui/login-client";
import { fromByteArray } from "base64-js";
import * as Crypto from "expo-crypto";
import { requireOptionalNativeModule } from "expo-modules-core";
import * as SecureStore from "expo-secure-store";
import * as WebBrowser from "expo-web-browser";
import { fetch as nativeFetch } from "expo/fetch";
import { z } from "zod";

const bridge =
  requireOptionalNativeModule<AndroidGoogleBridge>("KTGoogleSignIn");
const auth = createMapAuthClient("fuel-android", {
  origin: "https://fuel-api.digitie.mywire.org",
  fetch: nativeFetch,
});
export const callback = "digitie-fuel://oauth";
const key = "fuel.android.session.v1";
const tokenFormat = z.string().regex(/^[A-Za-z0-9._~-]{1,1024}$/);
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

async function authorize(remember: boolean) {
  let nonce: string;
  let idToken: string;
  try {
    const start = await auth.nativeStart(remember);
    nonce = start.nonce;
    idToken = await signInAndroidGoogle({
      clientId: start.client_id,
      nonce,
      bridge,
    });
  } catch (error) {
    if (error && typeof error === "object" && "code" in error) {
      if (error.code === "CANCELLED") return null;
      if (error.code === "UNAVAILABLE") return authorizeWeb(remember);
    }
    throw error;
  }
  // ID 토큰 교환을 시작한 뒤에는 브라우저 로그인을 다시 열지 않는다.
  return auth.nativeExchange(idToken, nonce);
}

async function authorizeWeb(remember: boolean) {
  // 검증 문자열과 일회용 코드는 이 브라우저 호출 동안에만 유지한다.
  const bytes = await Crypto.getRandomBytesAsync(32);
  const verifier = base64url(fromByteArray(bytes));
  const challenge = await Crypto.digestStringAsync(
    Crypto.CryptoDigestAlgorithm.SHA256,
    verifier,
    { encoding: Crypto.CryptoEncoding.BASE64 },
  );
  const url = await auth.start(base64url(challenge), remember);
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
  return auth.exchange(code, verifier);
}

const expired = "로그인이 만료되었습니다. 다시 로그인해 주세요.";

// 삭제가 끝나기 전에는 새 로그인을 받지 않는다. 삭제 실패 시에도 지도는 잠근다.
export function retryCleanup() {
  if (view.phase === "cleanup") return clearSession();
}

async function clearGoogle() {
  try {
    await bridge?.clear();
  } catch {
    // 기기 계정 선택 기록을 지우지 못해도 앱 세션 삭제와 서버 폐기는 계속한다.
  }
}

async function clearSession(
  message?: string,
  remember = true,
  revoke?: string,
  clearing?: Promise<void>,
) {
  show("busy");
  // 서버 응답을 기다리는 동안 앱이 닫혀도 기기에 세션이 남지 않도록 동시에 지운다.
  const remote = revoke
    ? auth.logout(revoke).then(
        () => true,
        () => false,
      )
    : true;
  try {
    await Promise.all([remember && SecureStore.deleteItemAsync(key), clearing]);
    show(
      "guest",
      (await remote)
        ? message
        : "이 기기에서 로그아웃했습니다. 서버의 세션 종료는 확인하지 못했습니다.",
    );
  } catch {
    await clearing;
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
    const session = await auth.session(token);
    if (session === null || session.remember_me !== remember) {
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
  const clearing = clearGoogle();
  let token: string | null = null;
  let message: string | undefined;
  try {
    token = previous?.token ?? (await SecureStore.getItemAsync(key));
  } catch {
    message = "서버의 세션 종료는 확인하지 못했습니다.";
  }
  await clearSession(
    message,
    previous?.remember,
    tokenFormat.safeParse(token).data,
    clearing,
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
