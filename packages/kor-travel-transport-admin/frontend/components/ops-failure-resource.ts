"use client";

import { useEffect, useRef, useState } from "react";
import { useOpsLive, type OpsLiveResume } from "@kor-travel/ui/ops";

import { getOpsTicket, pollOps, readOps, type Envelope } from "@/lib/ops-console-client";

export type FailureLive = { liveUrl: string | null; liveEnabled: boolean };
const TOPIC = "failure.signature";
const POLL_MS = 15_000;
const BURST_MS = 150;

export function useFailureResource<T>(path: string, { liveUrl, liveEnabled }: FailureLive, signature?: string) {
  const [result, setResult] = useState<{ path: string; value?: Envelope<T>; error?: string }>();
  const current = result?.path === path ? result : undefined;
  const meta = current?.value?.meta;
  const refresh = useRef<(resume?: OpsLiveResume, poll?: boolean) => void>(() => {});
  const [rejected, setRejected] = useState(false);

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

    async function load() {
      timer = undefined;
      reading = true;
      queued = false;
      try {
        const value = await readOps<T>(path, signal);
        if (signal.aborted || queued) return;
        setResult({ path, value });
        const { live_cursor: cursor, ledger_id: ledger } = value.meta;
        if (resume && cursor && ledger) {
          resume(cursor, ledger);
          resume = undefined;
        }
      } catch (error) {
        if (!signal.aborted && !queued) {
          setResult({ path, error: error instanceof Error ? error.message : String(error) });
        }
      } finally {
        reading = false;
        if (!signal.aborted && queued) schedule();
      }
    }

    refresh.current = schedule;
    void load();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      refresh.current = () => {};
    };
  }, [path]);

  const subs = liveEnabled && !rejected && meta?.live_cursor && meta.ledger_id
    ? [{ name: "failures", topic: TOPIC, since: meta.live_cursor, ledgerId: meta.ledger_id }]
    : [];
  const live = useOpsLive({
    ...(liveUrl ? { url: liveUrl, getTicket: getOpsTicket } : { transport: "polling" as const }),
    poll: pollOps, subs, enabled: subs.length > 0,
    // 같은 서명의 집계 시점과 원장 순서가 다를 수 있어 본문 대신 REST를 다시 읽는다.
    onEvent: (_, event) => {
      if (event.topic === TOPIC && (!signature || event.key === signature)) refresh.current();
    },
    onReset: (_, reason, resume) => {
      if (reason.startsWith("error:")) setRejected(true);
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
    data: current?.value?.data ?? null, meta, loading: !current, error: current?.error,
    onRetry: () => refresh.current(),
  };
}
