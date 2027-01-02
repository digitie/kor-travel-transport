import type { NextRequest } from "next/server";

import { proxyMyCar } from "@/lib/my-car-server";

async function handle(request: NextRequest, context: { params: Promise<{ path?: string[] }> }) {
  return proxyMyCar(request, ((await context.params).path ?? []).join("/"));
}

export { handle as DELETE, handle as GET, handle as PATCH, handle as POST };
