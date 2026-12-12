import { createHash, randomUUID } from "node:crypto";

export function opsAdminHeaders(actor: string, token: string, requestId = randomUUID()) {
  return new Headers({
    accept: "application/json, application/problem+json",
    "x-request-id": requestId,
    "x-transport-admin-token": token,
    "x-transport-admin-actor": createHash("sha256").update("transport/ops/admin\0").update(actor).digest("hex"),
  });
}

export function opsAdminToken() {
  const token = process.env.TRANSPORT_ADMIN_WRITE_TOKEN ?? "";
  return /^[!-~]{32,512}$/.test(token) ? token : null;
}

export function opsApiOrigin() {
  try {
    const base = new URL(process.env.TRANSPORT_API_INTERNAL_URL ?? "http://127.0.0.1:12302");
    return ["http:", "https:"].includes(base.protocol) && !base.username && !base.password ? base : null;
  } catch {
    return null;
  }
}
