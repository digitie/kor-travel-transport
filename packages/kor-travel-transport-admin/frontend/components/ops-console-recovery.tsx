"use client";

import { useState, type FormEvent } from "react";
import { OpsJsonButton, OpsScreenFallback, type OpsActionOutcome } from "@kor-travel/ui/ops";

import { recoverOpsAction } from "@/lib/ops-console-client";
import { Button } from "@/components/ui/button";
import { useOpsResource } from "./ops-console-resource";

const labels: Record<OpsActionOutcome["result"], string> = {
  accepted: "수락됨", unchanged: "변경 없음", blocked: "차단됨", unknown: "결과 미확정", rejected: "거부됨",
};

export function ActionRecovery({ id }: { id: string }) {
  const state = useOpsResource<OpsActionOutcome & { observed?: OpsActionOutcome | null }>(`actions/${encodeURIComponent(id)}`);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const action = state.data;
  const force = action?.action === "run.force_terminate";
  async function recover(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const fields = new FormData(event.currentTarget);
    setBusy(true);
    setMessage(null);
    try {
      const result = await recoverOpsAction(id, String(fields.get("reason")).trim(),
        force ? String(fields.get("confirm_text")) : undefined);
      setMessage(`${labels[result.result]}${result.reason_code ? ` · ${result.reason_code}` : ""}`);
      state.onRetry();
    } catch {
      setMessage("복구 결과를 확인하지 못했습니다. 상태를 다시 조회하세요.");
    } finally {
      setBusy(false);
    }
  }
  if (!action) return <OpsScreenFallback {...state} slot="transport-action" />;
  return <section className="space-y-3">
    <h2>동작 결과</h2>
    <p>{action.action} · {action.target.id} · {labels[action.result]}</p>
    <p>동작 ID <code>{id}</code></p>
    {action.observed && <p>원천에서 확인한 상태 · {labels[action.observed.result]}</p>}
    {action.effect && <OpsJsonButton value={action.effect} />}
    {action.result === "unknown" && <form onSubmit={recover} className="max-w-lg space-y-3">
      <label className="block">복구 사유
        <input name="reason" required maxLength={500} className="block w-full rounded-control border border-border p-2" />
      </label>
      {force && <label className="block">강제 종료 확인 문구 <code>{action.target.id.slice(0, 8)}</code>
        <input name="confirm_text" required maxLength={200} autoComplete="off" className="block w-full rounded-control border border-border p-2" />
      </label>}
      <Button type="submit" disabled={busy || state.loading}>복구 요청</Button>
    </form>}
    <Button type="button" variant="outline" disabled={state.loading} onClick={state.onRetry}>상태 다시 조회</Button>
    {message && <p role="status">{message}</p>}
  </section>;
}
