import storage from "@react-native-async-storage/async-storage";
import * as WebBrowser from "expo-web-browser";
import { returned } from "@web/lib/my-car";
import { car } from "./api";

/** 현대자동차 로그인을 마치고 앱으로 돌아오는 주소. */
export const callback = "digitie-fuel://car";
/** 이 앱이 연결을 시작해 돌아오기를 기다린다는 표시. */
const startedKey = "fuel.car.started";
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
 * 돌아온 값은 지도가 나올 때까지 맡아 둔다. 그동안 앱이 꺼졌으면 로그인 확인이 끝난 뒤다. 한 번 쓰는 값이고
 * 연결을 시작한 계정이 아니면 서버가 받지 않는다.
 */
export function receive(url: string) {
  if (url !== callback && !url.startsWith(callback + "?")) return false;
  void accept(
    returned("#" + url.slice(callback.length + 1)) ??
      returned("#car_error=expired")!,
  );
  return true;
}
/** 시작한 연결 하나에 한 번만 받는다. 최근 앱에서 다시 열면 Android가 지난 링크를 또 주기 때문이다. */
async function accept(next: Arrival) {
  if (!(await storage.getItem(startedKey).catch(() => null))) return;
  await storage.removeItem(startedKey).catch(() => {});
  put(next);
}
/** 값을 꺼내 비운다. */
export function take() {
  const value = arrival;
  put(undefined);
  return value;
}
/** 로그아웃하면 앞 사람의 값을 버린다. */
export const drop = () => put(undefined);

/** 브라우저에서 로그인한다. 결과는 앱 링크로 돌아온다. */
export async function connect() {
  const url = await car.connect();
  await storage.setItem(startedKey, "1");
  // 따로 연 작업에는 앱이 죽어도 지난 로그인 화면이 남아, 다시 눌렀을 때 그 화면이 나온다. 앱과 같은 작업에 연다.
  await WebBrowser.openAuthSessionAsync(url, callback, { createTask: false });
}
