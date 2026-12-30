import type { NextRequest } from "next/server";

import { proxyMapAuth } from "@/lib/map-session-server";

async function handle(request: NextRequest, context: { params: Promise<{ client: string; action: string }> }) {
  const { client, action } = await context.params;
  return proxyMapAuth(request, client, action);
}

export { handle as GET, handle as POST };
