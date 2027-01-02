import * as WebBrowser from "expo-web-browser";
import { returned } from "@web/lib/my-car";
import { car } from "./api";

/** 현대자동차 로그인을 마치고 앱으로 돌아오는 주소. */
export const callback = "digitie-fuel://car";
type Arrival = NonNullable<ReturnType<typeof returned>>;
let arrival: Arrival | undefined;
const listeners = new Set<() => void>();

function put(next: Arrival | undefined) {
  arrival = next;
  listeners.forEach((notify) => notify());
}
export function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
export const waiting = () => arrival !== undefined;

/**
 * 돌아온 값은 로그인 확인이 끝나 지도가 다시 나올 때까지 맡아 둔다. 한 번 쓰는 값이고
 * 연결을 시작한 계정이 아니면 서버가 받지 않는다.
 */
export function receive(url: string) {
  if (url !== callback && !url.startsWith(callback + "?")) return false;
  put(
    returned("#" + url.slice(callback.length + 1)) ??
      returned("#car_error=expired")!,
  );
  return true;
}
/** 값을 꺼내 비운다. */
export function take() {
  const value = arrival;
  arrival = undefined;
  return value;
}
/** 로그아웃하면 앞 사람의 값을 버린다. */
export const drop = () => put(undefined);

/** 브라우저에서 로그인한다. 결과는 앱 링크로 돌아온다. */
export async function connect() {
  await WebBrowser.openAuthSessionAsync(await car.connect(), callback);
}
