import { proxyParkingAuth } from "@/lib/parking-auth.server";

async function handle(request: Request, context: { params: Promise<{ action: string }> }) {
  const { action } = await context.params;
  const base = (process.env.BACKEND_INTERNAL_URL ?? "http://127.0.0.1:12302").replace(/\/$/, "");
  return proxyParkingAuth(request, action, base);
}

export { handle as GET, handle as POST };
