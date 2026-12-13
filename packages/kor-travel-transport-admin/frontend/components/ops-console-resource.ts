"use client";

import { useCallback, useEffect, useState } from "react";

import { readOps, type Envelope } from "@/lib/ops-console-client";

export function useOpsResource<T>(path: string | null) {
  const [revision, setRevision] = useState(0);
  const [settled, setSettled] = useState<{
    path: string; revision: number; value?: Envelope<T>; error?: string;
  } | null>(null);
  const onRetry = useCallback(() => setRevision(value => value + 1), []);

  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    readOps<T>(path, controller.signal).then(
      value => { if (!controller.signal.aborted) setSettled({ path, revision, value }); },
      error => { if (!controller.signal.aborted) setSettled({ path, revision, error: String(error.message ?? error) }); },
    );
    return () => controller.abort();
  }, [path, revision]);

  const current = settled?.path === path ? settled : null;
  return {
    data: current?.value?.data ?? null, meta: current?.value?.meta,
    loading: !!path && current?.revision !== revision,
    error: current?.revision === revision ? current?.error : null,
    onRetry,
  };
}
