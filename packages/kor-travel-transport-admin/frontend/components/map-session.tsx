"use client";

import { Fuel, LogOut, Zap } from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { RememberMe } from "@kor-travel/ui/login";
import { defaultRemember } from "@kor-travel/ui/login-client";

import { GoogleMark } from "@/components/google-mark";
import { Button } from "@/components/ui/button";
import { beginLogin, endLogin, expired, finishLogin, signedIn, type MapClient } from "@/lib/map-session-client";
import "./public-map.css";

const LogOutAction = createContext<(() => void) | null>(null);

export function MapLogout() {
  const logout = useContext(LogOutAction);
  return logout ? <Button type="button" variant="outline" size="icon" className="map-logout"
    onClick={logout} aria-label="로그아웃" title="로그아웃"><LogOut aria-hidden="true" size={20} /></Button> : null;
}

type Stage = "checking" | "rechecking" | "signedIn" | "guest" | "starting" | "leaving" | "failed" | "logoutFailed";
const notices = {
  checking: "로그인 상태를 확인하고 있어요.",
  rechecking: "로그인 상태를 확인하고 있어요.",
  starting: "Google로 이동하고 있어요.",
  guest: "지도와 장소 정보를 보려면 로그인하세요.",
  failed: "로그인을 완료하지 못했어요. 연결 상태를 확인한 뒤 다시 시도해 주세요.",
  leaving: "로그아웃하고 있어요.",
  logoutFailed: "로그아웃을 확인하지 못했어요. 다시 시도해 주세요.",
};

export function MapSession({ client, children }: { client: MapClient; children: ReactNode }) {
  const [stage, setStage] = useState<Stage>("checking");
  const [remember, setRemember] = useState(() => defaultRemember("google"));
  const first = useRef<Promise<boolean> | null>(null);
  const revision = useRef(0);
  useEffect(() => {
    let mounted = true;
    const initial = first.current ??= finishLogin(client);
    function invalidate() {
      revision.current++;
      setStage("guest");
    }
    function check(promise: Promise<boolean>) {
      const n = ++revision.current;
      void promise.then(ok => {
        if (mounted && revision.current === n) setStage(ok ? "signedIn" : "guest");
      }, () => { if (mounted && revision.current === n) setStage("failed"); });
    }
    check(initial);
    function restore(event: PageTransitionEvent) {
      if (!event.persisted) return;
      // 보던 지도와 창은 두고 가리기만 한다. 로그인이 끝났으면 `check`가 치운다.
      setStage(last => last === "signedIn" || last === "rechecking" ? "rechecking" : "checking");
      check(signedIn(client));
    }
    window.addEventListener(expired, invalidate);
    window.addEventListener("pageshow", restore);
    return () => {
      mounted = false;
      window.removeEventListener(expired, invalidate);
      window.removeEventListener("pageshow", restore);
    };
  }, [client]);

  useEffect(() => {
    if (typeof BroadcastChannel !== "function") return;
    const channel = new BroadcastChannel("kt-map-" + client);
    function onMessage(event: MessageEvent<unknown>) {
      if (event.data !== "logout") return;
      revision.current++;
      setStage("guest");
    }
    channel.addEventListener("message", onMessage);
    return () => {
      channel.removeEventListener("message", onMessage);
      channel.close();
    };
  }, [client]);

  const logout = useCallback(() => {
    const n = ++revision.current;
    setStage("leaving");
    void endLogin(client).then(() => {
      if (revision.current === n) setStage("guest");
    }, () => { if (revision.current === n) setStage("logoutFailed"); });
  }, [client]);
  function login(keep: boolean) {
    setStage("starting");
    void beginLogin(client, keep).catch(() => setStage("failed"));
  }
  const covered = stage === "rechecking";
  const cover = useRef<HTMLElement>(null);
  // 창과 풍선은 문서 끝에 그려져 지도의 `inert`가 닿지 않는다. 가리는 동안 함께 막고 초점을 되돌린다.
  useLayoutEffect(() => {
    if (!covered) return;
    const focused = document.activeElement;
    const others = [...document.body.children].filter((node): node is HTMLElement =>
      node instanceof HTMLElement && !node.contains(cover.current) && !node.inert);
    others.forEach(node => { node.inert = true; });
    return () => {
      others.forEach(node => { node.inert = false; });
      if (focused instanceof HTMLElement && focused.isConnected) focused.focus({ preventScroll: true });
    };
  }, [covered]);
  const Icon = client === "fuel" ? Fuel : Zap;
  return <>
    {(stage === "signedIn" || covered) && <LogOutAction.Provider value={logout}><div className="map-session" inert={covered}>{children}</div></LogOutAction.Provider>}
    {stage !== "signedIn" && <main ref={cover} className="map-login" data-cover={covered || undefined}><section>
    <span className="map-login-mark"><Icon size={32} aria-hidden="true" /></span>
    <h1>{client === "fuel" ? "주변 유가 지도" : "전기차 충전소 지도"}</h1>
    <p role="status">{notices[stage]}</p>
    {(stage === "guest" || stage === "failed") && <>
      <Button type="button" className="map-login-google" onClick={() => login(remember)}><GoogleMark />Google로 로그인</Button>
      <RememberMe id="map-remember" checked={remember} onChange={setRemember} describedBy="map-remember-hint" />
      <p id="map-remember-hint" className="map-login-hint">공용 기기에서는 꺼 주세요.</p>
    </>}
    {stage === "logoutFailed" && <Button type="button" onClick={logout}>로그아웃 다시 시도</Button>}
  </section></main>}
  </>;
}
