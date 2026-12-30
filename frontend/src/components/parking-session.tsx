"use client";

import { GoogleLogin } from "@kor-travel/ui/login";
import { createMapAuthClient, createWebProof, defaultRemember } from "@kor-travel/ui/login-client";
import { CircleParking } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";

import { AppShell } from "@/components/app-shell";
import { Button } from "@/components/ui/button";
import { DashboardProvider } from "@/lib/dashboard-context";

const storage = "kt-parking-login";
const channelName = "kt-map-parking";
const notices = {
  checking: "로그인 상태를 확인하고 있어요.",
  guest: "주차 현황과 이력을 조회하고 요금을 계산하려면 Google로 로그인하세요.",
  starting: "Google로 이동하고 있어요.",
  failed: "로그인을 확인하지 못했어요. 다시 시도해 주세요.",
  leaving: "로그아웃하고 있어요.",
  logoutFailed: "로그아웃을 확인하지 못했어요.",
};
type Stage = keyof typeof notices | "ready";

async function begin(remember: boolean) {
  const { verifier, challenge } = await createWebProof();
  const url = await createMapAuthClient("parking").start(challenge, remember);
  sessionStorage.setItem(storage, JSON.stringify({
    verifier, saved: Date.now(), pathname: location.pathname, search: location.search,
  }));
  location.assign(url);
}

async function resume() {
  const client = createMapAuthClient("parking");
  const params = new URLSearchParams(location.hash.slice(1));
  if (!params.has("map_code") && !params.has("map_error")) return client.session();
  history.replaceState(history.state, "", location.pathname + location.search);
  const saved = sessionStorage.getItem(storage);
  sessionStorage.removeItem(storage);
  if (!saved || params.has("map_error") || params.getAll("map_code").length !== 1) return null;
  let state: unknown;
  try {
    state = JSON.parse(saved);
  } catch {
    return null;
  }
  if (!state || typeof state !== "object" || !("verifier" in state) || typeof state.verifier !== "string"
      || !("saved" in state) || typeof state.saved !== "number" || !("pathname" in state)
      || typeof state.pathname !== "string" || !("search" in state)) return null;
  const { verifier, saved: time, pathname, search } = state;
  if (!Number.isFinite(time) || Date.now() - time > 600000) return null;
  await client.exchange(params.get("map_code")!, verifier);
  // 발급된 HttpOnly 쿠키가 실제 브라우저에서 확인된 뒤에만 원래 화면을 연다.
  const session = await client.session();
  if (session && ["/", "/fees", "/analytics", "/history"].includes(pathname)
      && typeof search === "string" && (search === "" || search.startsWith("?"))
      && pathname + search !== location.pathname + location.search) {
    location.replace(pathname + search);
    return null;
  }
  return session;
}

export function ParkingSession({ children }: { children: ReactNode }) {
  const [stage, setStage] = useState<Stage>("checking");
  const [remember, setRemember] = useState(() => defaultRemember("google"));
  const initial = useRef<ReturnType<typeof resume> | null>(null);
  const revision = useRef(0);

  useEffect(() => {
    const abort = new AbortController();
    function check(promise: ReturnType<typeof resume>) {
      const id = ++revision.current;
      void promise.then(session => {
        if (!abort.signal.aborted && id === revision.current) setStage(session ? "ready" : "guest");
      }, () => { if (!abort.signal.aborted && id === revision.current) setStage("failed"); });
    }
    function close() {
      revision.current++;
      setStage("guest");
    }
    function restore(event: PageTransitionEvent) {
      if (!event.persisted) return;
      setStage("checking");
      check(createMapAuthClient("parking").session());
    }
    check(initial.current ??= resume());
    window.addEventListener("parking-session-expired", close, { signal: abort.signal });
    window.addEventListener("pageshow", restore, { signal: abort.signal });
    return () => {
      abort.abort();
    };
  }, []);

  useEffect(() => {
    if (typeof BroadcastChannel !== "function") return;
    const channel = new BroadcastChannel(channelName);
    channel.onmessage = () => window.dispatchEvent(new Event("parking-session-expired"));
    return () => channel.close();
  }, []);

  function logout() {
    const id = ++revision.current;
    setStage("leaving");
    void createMapAuthClient("parking").logout().then(() => {
      if (id === revision.current) setStage("guest");
      if (typeof BroadcastChannel === "function") {
        const channel = new BroadcastChannel(channelName);
        channel.postMessage("logout");
        channel.close();
      }
    }, () => { if (id === revision.current) setStage("logoutFailed"); });
  }

  if (stage === "ready") {
    return <DashboardProvider apiBaseUrl="/api/backend">
      <AppShell onLogout={logout}>{children}</AppShell>
    </DashboardProvider>;
  }
  return (
    <main className="grid min-h-dvh place-items-center p-5">
      <section className="grid w-full max-w-sm gap-4 rounded-xl border border-border bg-card p-7">
        <CircleParking className="size-9 text-brand" aria-hidden="true" />
        <h1 className="text-xl font-semibold">공항 주차 현황</h1>
        <p role="status" className="text-sm text-muted-foreground">{notices[stage]}</p>
        {(stage === "guest" || stage === "failed") && (
          <GoogleLogin id="parking-remember" checked={remember} onChange={setRemember}
            labelClassName="flex items-center gap-2 text-sm" inputClassName="size-4"
            buttonClassName="w-full" onLogin={keep => {
              setStage("starting");
              void begin(keep).catch(() => setStage("failed"));
            }} />
        )}
        {stage === "logoutFailed" && <Button type="button" onClick={logout}>로그아웃 다시 시도</Button>}
      </section>
    </main>
  );
}
