"use client";

import { useCallback, useEffect, useState } from "react";
import { loadWithTransientRetry } from "./place-retry";
import { loadPublicEv } from "./public-ev";

export type Loaded<T> = {
  data: T | null;
  /** `data`나 `error`가 지금 물은 것의 답이다. 아니면 앞의 답을 보이며 기다리는 중이다. */
  fresh: boolean;
  error: unknown;
  /** 기다린 지 조금 지났다. 바로 오는 답에 화면이 깜빡이지 않게 한다. */
  late: boolean;
  retry: () => void;
};
type Answer<T> = { path: string; data: T | null; error?: unknown };
const LATE_MS = 400;

/**
 * `path`가 바뀌면 앞 요청과 예약한 재조회를 취소하고 새로 묻는다. `beat`가 바뀌면 보이던 답을 둔 채 다시 묻는다.
 * 잠깐 혼잡하면 보이던 답을 둔 채 `Retry-After` 뒤에 한 번만 더 묻는다.
 */
export function usePublicEv<T>(path: string | null, read: (value: unknown) => T, beat = 0): Loaded<T> {
  const [attempt, setAttempt] = useState(0);
  const [answer, setAnswer] = useState<Answer<T>>();
  const [late, setLate] = useState<string>();
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    const timer = setTimeout(() => setLate(path), LATE_MS);
    loadWithTransientRetry<unknown>(loadPublicEv, path, controller.signal).then(read).then(
      data => { if (!controller.signal.aborted) setAnswer({ path, data }); },
      (error: unknown) => {
        // 다시 묻다가 실패하면 보이던 답을 둔다. 오래되면 화면이 대기 수를 숨긴다.
        if (!controller.signal.aborted) setAnswer(last => last?.path === path && last.data ? last : { path, data: null, error });
      },
    ).finally(() => clearTimeout(timer));
    return () => { controller.abort(); clearTimeout(timer); };
  }, [path, read, beat, attempt]);
  const retry = useCallback(() => { setAnswer(undefined); setAttempt(value => value + 1); }, []);
  const fresh = path !== null && answer?.path === path;
  return {
    data: path ? answer?.data ?? null : null, error: fresh ? answer.error : undefined,
    fresh, late: !fresh && path !== null && late === path, retry,
  };
}

const MINUTE = 60_000;
/** 1분마다, 그리고 화면으로 돌아올 때 바뀌는 지금 시각. 보이지 않는 동안은 멈춘다. */
export function useNow() {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const tick = () => { if (document.visibilityState === "visible") setNow(Date.now()); };
    const timer = setInterval(tick, MINUTE);
    document.addEventListener("visibilitychange", tick);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", tick); };
  }, []);
  return now;
}
