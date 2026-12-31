import { useState } from "react";

type Hold<T> = { turn: unknown; hand: number; scope: string; value: T | null };
type Watch = { open: boolean; keep?: boolean; turn: unknown; hand: number; scope: string; loading: boolean };

/** 지도를 직접 움직이거나 조건을 바꾸지 않았으면 붙든 값. */
function kept<T>(hold: Hold<T> | null, { hand, scope }: Watch) {
  return hold && hold.hand === hand && hold.scope === scope ? hold.value : null;
}

function nextHold<T>(hold: Hold<T> | null, live: T, watch: Watch): Hold<T> | null {
  const { turn, hand, scope } = watch, value = kept(hold, watch);
  if (!watch.open) return watch.keep && value ? hold : null;
  if (hold?.turn !== turn || !hold) return { turn, hand, scope, value: value ?? (watch.loading ? null : live) };
  return hold.value === value ? hold : { ...hold, value };
}

/**
 * 상세를 목록 옆에 두고 보는 동안(`open`) 지도가 옮겨 가도 목록을 고른 때의 것으로 둔다.
 * `keep`이면 닫은 뒤에도 지도를 움직이거나 조건을 바꿀 때까지 둔다(끝까지 읽은 목록과 초점을 지킨다).
 * 지도를 직접 움직이거나(`hand`가 오른다) 조건(`scope`)이 바뀌면 새 목록을 보이고, 다시 고르면(`turn`) 다시 붙든다.
 * 새 자료를 받는 중에 고른 목록은 앞 화면의 것이므로 붙들지 않는다.
 */
export function useSteady<T>(live: T, watch: Watch): T {
  const [hold, setHold] = useState<Hold<T> | null>(null);
  const next = nextHold(hold, live, watch);
  if (next !== hold) setHold(next);
  return next?.value ?? live;
}
