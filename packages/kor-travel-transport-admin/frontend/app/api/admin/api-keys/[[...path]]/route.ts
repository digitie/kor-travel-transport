// SPDX-License-Identifier: GPL-3.0-or-later
import type { NextRequest } from "next/server";

import { adminReply, adminWriteBody, proxyAdminApi } from "@/lib/admin-api";
import { isAllowedOrigin } from "@/lib/origin";

type Context = { params: Promise<{ path?: string[] }> };
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

async function handle(request: NextRequest, context: Context) {
  const { path = [] } = await context.params;
  const { method } = request;
  const list = path.length === 0;
  const one = path.length === 1 && uuid.test(path[0]);
  const usage = path.length === 2 && uuid.test(path[0]) && path[1] === "usage";
  const allowed = (method === "GET" && (list || usage)) || (method === "POST" && list)
    || ((method === "PATCH" || method === "DELETE") && one);
  if (!allowed || request.nextUrl.search) return adminReply("허용되지 않은 경로입니다.", 404);
  const target = ["/v1/admin/api-keys", ...path].join("/");
  if (method === "GET") return proxyAdminApi(request, target);
  if (!isAllowedOrigin(request)) return adminReply("허용되지 않은 요청입니다.", 403);
  if (method === "DELETE") return proxyAdminApi(request, target, { method });
  const body = await adminWriteBody(request, isAllowedOrigin);
  return typeof body === "string" ? proxyAdminApi(request, target, { method, body }) : body;
}

export { handle as GET, handle as POST, handle as PATCH, handle as DELETE };
