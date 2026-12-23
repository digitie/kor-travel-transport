import { isSameOriginRequest, parseOriginList, type RequestHeadersLike, type SameOriginOptions } from "@kor-travel/ui/admin-request";

const publicOrigins = () => process.env.TRANSPORT_UI_PUBLIC_ORIGINS ?? process.env.TRANSPORT_UI_PUBLIC_ORIGIN ?? "";

/** 설정한 공개 출처만 받는다. 설정이 비었으면 개발에서만 요청 자신의 출처를 받고 운영은 거절한다. */
export function adminOrigin(configured = publicOrigins()): SameOriginOptions {
  return {
    publicOrigins: parseOriginList(configured),
    matchRequestOrigin: !configured.trim() && process.env.NODE_ENV !== "production",
  };
}

/** 상태를 바꾸는 요청의 Origin이 허용한 출처인가. 판정은 `@kor-travel/ui/admin-request`가 한다. */
export const isAllowedOrigin = (request: RequestHeadersLike, configured?: string) =>
  isSameOriginRequest(request, adminOrigin(configured));
