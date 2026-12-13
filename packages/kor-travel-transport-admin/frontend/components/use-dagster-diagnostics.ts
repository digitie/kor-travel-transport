"use client";

import { useEffect, useState } from "react";

import { getDagsterOverview, type DagsterOverview } from "@/lib/dagster";
import { useOpsAccess } from "./ops-navigation";

// 홈과 수집 상태가 동일한 조회 권한을 따른다. 수집 상태는 갱신 실패 시 직전 결과를 유지한다.
export function useDagsterDiagnostics(reload: number, keepPrevious = false) {
  const { canDagster } = useOpsAccess();
  const [result, setResult] = useState<{ reload: number; data?: DagsterOverview; error?: string }>();
  useEffect(() => {
    if (!canDagster) return;
    const controller = new AbortController();
    const { signal } = controller;
    getDagsterOverview(signal).then(
      data => { if (!signal.aborted) setResult({ reload, data }); },
      reason => {
        if (signal.aborted) return;
        const error = reason instanceof Error ? reason.message : "상태 조회 실패";
        setResult(previous => ({ reload, error, data: keepPrevious ? previous?.data : undefined }));
      },
    );
    return () => controller.abort();
  }, [canDagster, keepPrevious, reload]);
  const loading = canDagster && result?.reload !== reload;
  return {
    canDagster, loading, error: canDagster && !loading ? result?.error : undefined,
    dagster: canDagster && (keepPrevious || !loading) ? result?.data ?? null : null,
  };
}
