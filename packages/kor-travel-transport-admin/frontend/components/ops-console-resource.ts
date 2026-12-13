"use client";

import { useCallback, useEffect, useState } from "react";

import { readOps, type Envelope } from "@/lib/ops-console-client";

export function useOpsResource<T>(path: string | null, scope = path) {
  const [revision, setRevision] = useState(0);
  const [settled, setSettled] = useState<{
    path: string; scope: string | null; revision: number; value?: Envelope<T>; error?: string;
  } | null>(null);
  const onRetry = useCallback(() => setRevision(value => value + 1), []);

  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    readOps<T>(path, controller.signal).then(
      value => { if (!controller.signal.aborted) setSettled({ path, scope, revision, value }); },
      error => { if (!controller.signal.aborted) setSettled({ path, scope, revision, error: String(error.message ?? error) }); },
    );
    return () => controller.abort();
  }, [path, scope, revision]);

  // 권한처럼 경로마다 다시 확인하는 응답은 이전 화면의 값을 재사용하지 않는다.
  const current = settled?.path === path && settled.scope === scope ? settled : null;
  if (settled && !current) setSettled(null);
  return {
    data: current?.value?.data ?? null, meta: current?.value?.meta,
    loading: !!path && current?.revision !== revision,
    error: current?.revision === revision ? current?.error : null,
    onRetry,
  };
}
