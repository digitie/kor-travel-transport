import { useState } from "react";

type Hold<T> = { turn: unknown; hand: number; scope: string; value: T | null };

/**
 * 상세를 목록 옆에 두고 보는 동안(`open`) 지도가 옮겨 가도 목록을 고른 때의 것으로 둔다.
 * `keep`이면 닫은 뒤에도 지도를 움직이거나 조건을 바꿀 때까지 둔다(끝까지 읽은 목록과 초점을 지킨다).
 * 지도를 직접 움직이거나(`hand`가 오른다) 조건(`scope`)이 바뀌면 새 목록을 보이고, 다시 고르면(`turn`) 다시 붙든다.
 * 새 자료를 받는 중에 고른 목록은 앞 화면의 것이므로 붙들지 않는다.
 */
export function useSteady<T>(live: T, { open, turn, hand, scope, loading, keep = false }: { open: boolean; keep?: boolean; turn: unknown; hand: number; scope: string; loading: boolean }): T {
  const [hold, setHold] = useState<Hold<T> | null>(null);
  let next = hold;
  if (!open) next = keep && hold?.value && hold.hand === hand && hold.scope === scope ? hold : null;
  else if (!hold || hold.turn !== turn) {
    const same = hold?.value && hold.hand === hand && hold.scope === scope ? hold.value : null;
    next = { turn, hand, scope, value: same ?? (loading ? null : live) };
  } else if (hold.value && (hold.hand !== hand || hold.scope !== scope)) next = { ...hold, value: null };
  if (next !== hold) setHold(next);
  return next?.value ?? live;
}
