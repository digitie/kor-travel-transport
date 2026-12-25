import type { UserPositionFailure } from "@kor-travel/ui/user-position";

/** 내 위치 찾기 실패 종류. 요청은 공용 함수가 하고, 문구와 "국내만" 조건은 이 화면의 것이다. */
export type LocateFailure = Exclude<UserPositionFailure, "cancelled"> | "outside";

/** 권한 창이 끝내 응답하지 않는 브라우저를 위한 안전 상한. 공용 요청의 단계별 시한을 더한 것(25초)보다 길게 둔다. */
export const LOCATE_WATCHDOG_MS = 30_000;

export const LOCATE_MESSAGES: Record<LocateFailure, string> = {
  unsupported: "이 브라우저에서는 위치를 사용할 수 없습니다.",
  insecure: "보안 연결(HTTPS)에서만 위치를 사용할 수 있습니다.",
  denied: "위치 권한이 거부되었습니다. 브라우저 설정에서 이 사이트의 위치 권한을 허용해 주세요.",
  unavailable: "현재 위치를 확인할 수 없습니다. 잠시 뒤 다시 시도해 주세요.",
  timeout: "위치 확인 시간이 초과되었습니다. 다시 시도해 주세요.",
  outside: "국내 위치에서만 주변 유가를 볼 수 있습니다.",
};

/** 다시 시도로 풀릴 수 있는 실패만 재시도 버튼을 보인다. */
export const RETRYABLE_LOCATE_FAILURES: ReadonlySet<LocateFailure> = new Set(["unavailable", "timeout"]);
