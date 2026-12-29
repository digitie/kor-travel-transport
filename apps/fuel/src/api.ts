import { TransportError } from "@web/lib/journey";
import {
  parseRetryAfter,
  publicFuelGet,
  refreshPublicFuel,
  type FuelRefreshRequest,
} from "@web/lib/public-fuel";
export const ORIGIN = "https://fuel.digitie.mywire.org";
export const request: typeof fetch = async (input, init) => {
  if (typeof input !== "string" || !input.startsWith("/api/public/fuel/"))
    throw Error("올바르지 않은 경로입니다.");
  const headers = new Headers(init?.headers);
  if (init?.method === "POST") headers.set("Origin", ORIGIN);
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (init?.signal?.aborted) abort();
  init?.signal?.addEventListener("abort", abort);
  const timer = setTimeout(abort, init?.method === "POST" ? 120000 : 30000);
  try {
    const response = await fetch(ORIGIN + input, {
      ...init,
      headers,
      credentials: "omit",
      signal: controller.signal,
    });
    if (input.endsWith("/nearby") && response.status === 503)
      throw new TransportError(
        "최저가 조회가 혼잡합니다.",
        503,
        parseRetryAfter(response.headers.get("retry-after")),
      );
    return response;
  } finally {
    clearTimeout(timer);
    init?.signal?.removeEventListener("abort", abort);
  }
};
export function get<T>(path: string, signal?: AbortSignal) {
  return publicFuelGet<T>(path.replace(/^transport\//, ""), signal, request);
}
export const refresh = (target: FuelRefreshRequest) =>
  refreshPublicFuel(target, request);
