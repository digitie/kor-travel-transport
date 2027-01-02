import storage from "@react-native-async-storage/async-storage";
import type { RefObject } from "react";
import type { Region } from "./Filters";
import type { Camera } from "./model";
import type { Nav } from "./navigation";
import type { Seek } from "./usePosition";

/** 보던 지도와 창. */
export type Kept = {
  camera: Camera;
  nav: Nav;
  region: Region | null;
  linkProduct: string | null;
  order: string;
  expanded: boolean;
  seek: RefObject<Seek | undefined>;
};
// 모양을 바꾸면 번호를 올린다. 앱을 업데이트한 직후에 옛 모양을 읽지 않는다.
const key = "fuel.kept.v1";
const life = 30 * 60_000;
// 글자 크기를 바꾸면 Android가 화면만 새로 만든다. 그때도 남도록 화면 밖에 둔다.
let kept: Kept | undefined;

export const lastSeen = () => kept;
export function keep(next: Kept) {
  kept = next;
}
/** 뒤로 갈 때 기기에 적는다. 메모리가 모자라 앱이 꺼져도 30분 안에 돌아오면 보던 자리를 연다. */
export function saveSeen() {
  if (kept)
    void storage
      .setItem(key, JSON.stringify({ at: Date.now(), kept }))
      .catch(() => {});
}
export async function loadSeen() {
  if (kept) return;
  try {
    const saved = JSON.parse((await storage.getItem(key)) ?? "null");
    const age = Date.now() - saved?.at;
    if (age >= 0 && age < life) kept = saved.kept;
    else if (saved) forgetSeen();
  } catch {
    // 읽지 못하면 처음 화면으로 연다.
  }
}
/** 로그아웃하거나 로그인이 끝나면 앞 사람이 보던 자리를 지운다. */
export function forgetSeen() {
  kept = undefined;
  void storage.removeItem(key).catch(() => {});
}
