import { createAdminPageGate } from "@kor-travel/ui/admin-auth";
import { NextResponse, type NextRequest } from "next/server";

import { adminAuth } from "@/lib/admin-auth";
import { sanitizeLocalPath } from "@/lib/navigation";

const gate = createAdminPageGate({ ...adminAuth, sanitizeNext: sanitizeLocalPath });

export async function proxy(request: NextRequest) {
  const { pathname } = request.nextUrl;
  const mode = process.env.TRANSPORT_UI_MODE;
  if ((mode === "ev" || mode === "fuel") && pathname.startsWith("/map-auth/" + mode + "/")) return NextResponse.next();
  // 내 차는 공개 Fuel·EV 웹에만 있다. 관리 화면에는 없는 주소다.
  if (pathname === "/api/my-car" || pathname.startsWith("/api/my-car/")) {
    return mode === "ev" || mode === "fuel" ? NextResponse.next() : new NextResponse(null, { status: 404 });
  }
  if (process.env.TRANSPORT_UI_MODE === "ev") {
    const api = /^\/api\/public\/ev\/(?:health|map|search|stations(?:\/[A-Za-z0-9_-]{1,64})?)$/.test(pathname);
    const asset = pathname.startsWith("/_next/static/") || pathname.startsWith("/maplibre/")
      || (process.env.NODE_ENV === "development" && pathname === "/_next/webpack-hmr");
    if (!api && !asset && pathname !== "/" && pathname !== "/public/ev") return new NextResponse(null, { status: 404 });
    const methods = api ? ["GET", "HEAD", "OPTIONS"] : ["GET", "HEAD"];
    if (!methods.includes(request.method)) {
      return new NextResponse(null, { status: 405, headers: { Allow: methods.join(", ") } });
    }
    if (pathname !== "/") return NextResponse.next();
    const target = request.nextUrl.clone();
    target.pathname = "/public/ev";
    return NextResponse.rewrite(target);
  }
  if (process.env.TRANSPORT_UI_MODE === "fuel") {
    if (pathname === "/.well-known/assetlinks.json") {
      if (!["GET", "HEAD"].includes(request.method)) return new NextResponse(null, { status: 405, headers: { Allow: "GET, HEAD" } });
      return NextResponse.json([{
        relation: ["delegate_permission/common.handle_all_urls"],
        target: { namespace: "android_app", package_name: "org.digitie.fuel", sha256_cert_fingerprints: ["A4:C6:EA:58:7A:2B:F5:46:FF:FB:0F:62:97:FE:64:C3:87:0E:84:5B:B2:04:30:ED:D7:CF:16:77:69:7F:0D:93"] },
      }]);
    }
    const api = pathname.startsWith("/api/public/fuel/");
    const allowed = pathname === "/" || pathname === "/public/fuel" || pathname === "/statistics" || pathname === "/public/fuel/statistics" || api
      || pathname.startsWith("/_next/") || pathname.startsWith("/maplibre/")
      || pathname.startsWith("/fuel-brands/") || pathname === "/favicon.ico";
    if (!allowed) return new NextResponse(null, { status: 404 });
    const postOnly = pathname === "/api/public/fuel/refresh" || pathname === "/api/public/fuel/nearby";
    const methods = postOnly ? ["POST", "OPTIONS"] : ["GET", "HEAD", ...(api ? ["OPTIONS"] : [])];
    if (!methods.includes(request.method)) {
      return new NextResponse(null, { status: 405, headers: { Allow: methods.join(", ") } });
    }
    // 공개 주소는 `/`(지도)와 `/statistics`(지역별 통계)다. 실제 page는 /public/fuel 아래에 있다.
    if (pathname === "/" || pathname === "/statistics") {
      const target = request.nextUrl.clone(); target.pathname = pathname === "/" ? "/public/fuel" : "/public/fuel/statistics";
      return NextResponse.rewrite(target);
    }
    return NextResponse.next();
  }
  // API는 저마다 세션을 확인한다. 화면은 여기서 서명과 폐기까지 확인하고, `/login`도 `gate`에 맡긴다.
  if (pathname.startsWith("/api/") || pathname.startsWith("/_next/")) return NextResponse.next();
  return (await gate(request)) ?? NextResponse.next();
}

export const config = { matcher: ["/((?!favicon.ico).*)"] };
