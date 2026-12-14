"use client";

import { useEffect, useRef, useState } from "react";
import { opsLiveTransport, useOpsLive, type OpsLiveResume } from "@kor-travel/ui/ops";

import { discardAdminView } from "@/lib/admin-logout";
import { getOpsTicket, pollOps, readOps, type Envelope } from "@/lib/ops-console-client";

export type FailureLive = { liveUrl: string | null; liveEnabled: boolean; verify?: (signal: AbortSignal) => Promise<string | null> };
const TOPIC = "failure.signature";
const POLL_MS = 15_000;
const BURST_MS = 150;

export function useFailureResource<T>(path: string, { liveUrl, liveEnabled, verify }: FailureLive, signature?: string) {
  const [generation, setGeneration] = useState(0);
  const [result, setResult] = useState<{ path: string; generation: number; value?: Envelope<T>; error?: string }>();
  const current = result?.path === path && result.generation === generation ? result : undefined;
  const meta = current?.value?.meta;
  const refresh = useRef<(resume?: OpsLiveResume, poll?: boolean) => void>(() => {});
  const [rejected, setRejected] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const pending = useRef<AbortController | null>(null);

  async function reconnect() {
    if (!verify || pending.current) return;
    const request = new AbortController();
    pending.current = request;
    setChecking(true);
    try {
      const approved = await verify(request.signal);
      if (request.signal.aborted || !approved) return;
      // 거절된 구독과 이전 위치는 재사용하지 않는다. 새 REST 응답만 구독을 시작한다.
      setGeneration(value => value + 1);
      setRejected(null);
    } catch {
      if (!request.signal.aborted) discardAdminView();
    } finally {
      if (pending.current === request) {
        pending.current = null;
        setChecking(false);
      }
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number | undefined;
    let reading = false;
    let queued = false;
    let resume: OpsLiveResume | undefined;

    function schedule(next?: OpsLiveResume, poll = false) {
      if (poll && reading) return;
      if (next) resume = next;
      if (reading) queued = true;
      else timer ??= window.setTimeout(load, BURST_MS);
    }

    function settle(outcome: { value: Envelope<T> } | { error: string }) {
      reading = false;
      if (signal.aborted) return;
      if (queued) {
        schedule();
        return;
      }
      setResult({ path, generation, ...outcome });
      if (resume && "value" in outcome) {
        const { live_cursor: cursor, ledger_id: ledger } = outcome.value.meta;
        if (cursor && ledger) {
          resume(cursor, ledger);
          resume = undefined;
        }
      }
    }

    function load() {
      timer = undefined;
      reading = true;
      queued = false;
      readOps<T>(path, signal).then(
        value => settle({ value }),
        (error: unknown) => settle({ error: error instanceof Error ? error.message : String(error) }),
      );
    }

    refresh.current = schedule;
    load();
    return () => {
      controller.abort();
      pending.current?.abort();
      window.clearTimeout(timer);
      refresh.current = () => {};
    };
  }, [path, generation]);

  const subs = liveEnabled && !rejected && meta?.live_cursor && meta.ledger_id
    ? [{ name: "failures", topic: TOPIC, since: meta.live_cursor, ledgerId: meta.ledger_id }]
    : [];
  const live = useOpsLive({
    ...opsLiveTransport({ url: liveUrl, getTicket: getOpsTicket, poll: pollOps }),
    subs, enabled: subs.length > 0, sessionKey: generation, onDenied: discardAdminView,
    // 같은 서명의 집계 시점과 원장 순서가 다를 수 있어 본문 대신 REST를 다시 읽는다.
    onEvent: (_, event) => {
      if (event.topic === TOPIC && (!signature || event.key === signature)) refresh.current();
    },
    onReset: (_, reason, resume) => {
      if (reason.startsWith("error:")) setRejected(reason);
      else refresh.current(resume);
    },
  });

  const fallback = !subs.length || live.state !== "live";
  useEffect(() => {
    if (!fallback) return;
    const timer = window.setInterval(() => refresh.current(undefined, true), POLL_MS);
    return () => window.clearInterval(timer);
  }, [fallback, path]);

  return {
    connection: liveEnabled ? {
      state: !subs.length ? "polling" as const : live.state,
      rejected, checking, reconnect: verify ? reconnect : undefined, updated: meta?.generated_at,
    } : null,
    data: current?.value?.data ?? null, meta, loading: !current, error: current?.error,
    onRetry: () => refresh.current(),
  };
}
