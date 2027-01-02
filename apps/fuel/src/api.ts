import { fetch as nativeFetch } from "expo/fetch";
import { TransportError } from "@web/lib/journey";
import {
  parseRetryAfter,
  publicFuelGet,
  refreshPublicFuel,
  type FuelRefreshRequest,
} from "@web/lib/public-fuel";
import { myCarClient } from "@web/lib/my-car";
import { activeSession, unauthorized } from "./auth";

// 공유 링크 및 웹 BFF의 수동 갱신 경로에만 사용하는 고정 출처다.
export const ORIGIN = "https://fuel.digitie.mywire.org";
const gateway = "https://fuel-api.digitie.mywire.org/v1/transport/fuel/";
const carGateway = "https://fuel-api.digitie.mywire.org/v1/my-car/fuel-android";
const read =
  /^(places|stations|statistics|statistics\/history|price-distribution|area-catalog|region-boundary|stations\/[1-9][0-9]*\/price-history)(\?[^#\s\\]*)?$/;

const denied = () => new TransportError("로그인이 필요합니다.", 401, 0);

/** Android Bearer로 고정한 주소만 부른다. 지도를 잠그거나 로그아웃하면 함께 멈춘다. */
async function send(
  url: string,
  init: { method: string; body?: string; signal?: AbortSignal | null },
  timeout: number,
  origin?: string,
) {
  const session = activeSession();
  if (!session) throw denied();
  const controller = new AbortController();
  const abort = () => controller.abort();
  const signal = session.controller.signal;
  if (init.signal?.aborted) abort();
  init.signal?.addEventListener("abort", abort);
  signal.addEventListener("abort", abort);
  const timer = setTimeout(abort, timeout);
  try {
    const response = await nativeFetch(url, {
      method: init.method,
      headers: {
        Authorization: "Bearer " + session.token,
        "Cache-Control": "no-store",
        ...(origin && { Origin: origin }),
        ...(init.body !== undefined && { "Content-Type": "application/json" }),
      },
      body: init.body,
      credentials: "omit",
      redirect: "error",
      signal: controller.signal,
    });
    if (response.status === 401) await unauthorized(session);
    if (session !== activeSession()) throw denied();
    return response;
  } finally {
    clearTimeout(timer);
    init.signal?.removeEventListener("abort", abort);
    signal.removeEventListener("abort", abort);
  }
}

/** 내 차. 허용한 계정이 아니면 404다. */
export const car = myCarClient((path, init) =>
  send(carGateway + path, init, 30000),
);

export const request: typeof fetch = async (input, init) => {
  const prefix = "/api/public/fuel/";
  const path =
    typeof input === "string" && input.startsWith(prefix)
      ? input.slice(prefix.length)
      : "";
  const method = init?.method ?? "GET";
  const post = method === "POST" && typeof init?.body === "string";
  const nearby = post && path === "nearby";
  const manual = post && path === "refresh";
  if (!manual && !nearby && (method !== "GET" || !read.test(path)))
    throw Error("올바르지 않은 경로입니다.");

  const response = await send(
    manual ? ORIGIN + "/api/public/fuel/refresh" : gateway + path,
    {
      method,
      body: post ? (init?.body as string) : undefined,
      signal: init?.signal,
    },
    post ? 120000 : 30000,
    manual ? ORIGIN : undefined,
  );
  if (nearby && response.status === 503)
    throw new TransportError(
      "최저가 조회가 혼잡합니다.",
      503,
      parseRetryAfter(response.headers.get("retry-after")),
    );
  return response;
};

export function get<T>(path: string, signal?: AbortSignal) {
  return publicFuelGet<T>(path.replace(/^transport\//, ""), signal, request);
}

export const refresh = (target: FuelRefreshRequest) =>
  refreshPublicFuel(target, request);
