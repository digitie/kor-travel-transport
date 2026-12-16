import type { NextRequest } from "next/server";

function normalizeOrigin(value: string) {
  // URL 파서가 빈 쿼리, 상위 경로, 비표준 IPv4 표기를 지우기 전에 걸러 낸다.
  const match = /^https?:\/\/(\[[a-f0-9:.]+\]|[a-z0-9.-]+)(?::[0-9]{1,5})?\/?$/i.exec(value);
  if (!match) return null;
  const host = match[1].toLowerCase();
  try {
    const parsed = new URL(value);
    if (parsed.port === "0") return null;
    if (!host.startsWith("[") && (parsed.hostname !== host || host.length > 253 ||
      host.split(".").some(label => !/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label)))) return null;
    return parsed.origin;
  } catch {
    return null;
  }
}

export function isAllowedOrigin(
  request: NextRequest,
  configuredOrigins = process.env.TRANSPORT_UI_PUBLIC_ORIGINS ?? process.env.TRANSPORT_UI_PUBLIC_ORIGIN ?? "",
) {
  const origin = normalizeOrigin(request.headers.get("origin") ?? "");
  if (!origin) return false;
  const configured = configuredOrigins
    .split(",")
    .map((value) => normalizeOrigin(value.trim()))
    .filter((value): value is string => Boolean(value));
  if (configuredOrigins.trim()) return configured.includes(origin);
  return process.env.NODE_ENV !== "production" && origin === request.nextUrl.origin;
}
