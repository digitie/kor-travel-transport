"use client";

import { ArrowLeft, BatteryMedium, CarFront, ChevronRight, Fuel, Gauge, MapPinOff, RefreshCw, TriangleAlert, Unlink, X } from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import { usePanelConfirm } from "@kor-travel/ui/confirm-dialog";
import { useDialogFocusReturn } from "@kor-travel/ui/dialog-focus-return";

import { Button } from "@/components/ui/button";
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import {
  basis, batteryText, bothBasis, burnsFuel, cardText, carFor, chargeable, chargeKnown, chargeText, chipText, failureOf, gone, hasNoCars, isReading, km, lowFuel,
  MY_CAR_FUELS, myCar, NO_CAR, noRange, NOT_REVOKED, noticeText, otherBasis, rangeFailed, reread, returned, warningText, warningTone,
  type MyCar, type MyCarChange, type MyCarFuel, type MyCarState,
} from "@/lib/my-car";
import "./public-map.css";
import "./my-car.css";

type App = "fuel" | "ev";
type Shared = { app: App; data: MyCarState; open: (from: HTMLElement) => void };
const Context = createContext<Shared | null>(null);
/** 허용한 계정이 아니면 null이다. 부르는 쪽은 아무것도 그리지 않는다. */
export const useMyCar = () => useContext(Context);
/** 이 앱에서 볼 차. 연결하지 않았거나 차가 없으면 없다. */
export function useMyCarFor() {
  const shared = useMyCar();
  return shared && shared.data.state !== "none" ? carFor(shared.app, shared.data.cars) : undefined;
}
/** 지금 보이는 단추나 카드. 저절로 열린 창을 닫으면 여기로 초점이 간다. */
const shownEntry = () => [...document.querySelectorAll<HTMLElement>(".my-car-chip, .my-car-side")].find(item => item.offsetParent !== null) ?? null;
/** 첫 읽기가 길어질 때 다시 확인하는 간격. */
const READING_MS = 5_000;

type Settle = (next: MyCarState | null) => Promise<void>;
/** 지금 로그인한 계정의 값. 쓸 수 없는 계정이면 null, 잠시 안 되면 undefined다. */
const stored = () => myCar.read().catch((reason: unknown) => gone(reason) ? null : undefined);

/** 저장한 값. 쓸 수 없는 계정이면(404) 비우고 더 묻지 않는다. 잠시 안 되는 것이면 앞의 값을 두고 화면에 돌아올 때 다시 읽는다. */
function useStored(onGone: () => void) {
  const [data, setData] = useState<MyCarState | null>(null);
  const turn = useRef(0), off = useRef(false);
  const show = useCallback((next: MyCarState | null) => {
    turn.current += 1;
    off.current = next === null;
    setData(next);
    if (!next) onGone();
  }, [onGone]);
  /** 요청을 보내기 전에 부른다. 답을 기다리는 사이 다른 답을 보였으면(계정이 바뀜, 연결을 끊음) 그 답을 버리고 다시 읽는다. */
  const begin = useCallback((): Settle => {
    let started = turn.current;
    return async answer => {
      let next = answer;
      while (started !== turn.current) {
        started = turn.current;
        const latest = await stored();
        if (latest === undefined) return;
        next = latest;
      }
      show(next);
    };
  }, [show]);
  const read = useCallback(async () => {
    const settle = begin(), next = await stored();
    if (next !== undefined) await settle(next);
  }, [begin]);
  // 읽어도 되는 때면 다시 읽는다.
  const again = useCallback(() => { if (document.visibilityState === "visible" && !off.current) void read(); }, [read]);
  useEffect(() => {
    // 다른 탭에서 계정을 바꿨을 수 있어 돌아올 때마다 확인한다. 서버가 10분 동안 저장한 값을 주므로 현대자동차는 부르지 않는다.
    document.addEventListener("visibilitychange", again);
    return () => document.removeEventListener("visibilitychange", again);
  }, [again]);
  const reading = data !== null && isReading(data);
  useEffect(() => {
    if (!reading) return;
    const timer = setInterval(again, READING_MS);
    return () => clearInterval(timer);
  }, [again, reading]);
  return { data, begin, read };
}

/** 값을 읽고 "내 차" 창을 맡는다. 없는 기능이면(404) 조용히 비워 둔다. */
export function MyCarProvider({ app, children }: { app: App; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const { data, begin, read } = useStored(useCallback(() => setOpen(false), []));
  const [message, setMessage] = useState("");
  // 지도가 주소를 고치기 전에 현대자동차에서 돌아온 값을 읽는다.
  const [back] = useState(() => typeof window === "undefined" ? null : returned(window.location.hash));
  const finishing = useRef<ReturnType<typeof myCar.finish> | null>(null);
  useEffect(() => {
    let live = true;
    const tell = (text: string) => { if (live) { setMessage(text); setOpen(true); } };
    if (back) {
      window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
      if ("code" in back) {
        const settle = begin();
        finishing.current ??= myCar.finish(back.code);
        void finishing.current.then(async next => { if (live) { await settle(next.data); tell(next.message); } }, async reason => {
          await read();
          tell(failureOf(reason, "현대자동차에 연결하지 못했습니다. 다시 시도해 주세요."));
        });
      } else {
        void read().then(() => tell(back.error));
      }
    } else void read();
    return () => { live = false; };
  }, [back, begin, read]);
  const from = useRef<HTMLElement | null>(null);
  const title = useRef<HTMLHeadingElement>(null);
  // 현대자동차에서 돌아와 저절로 열리면 제목으로 간다. 새 페이지라 브라우저가 손으로 왔는지 몰라 단추에 늘 테두리를 그린다.
  // 직접 연 때는 첫 단추로 가고, 키보드로 연 때만 테두리가 보인다.
  const focus = useDialogFocusReturn({ initialFocus: () => from.current ? null : title.current, finalFocus: () => from.current ?? shownEntry() });
  const show = useCallback((button: HTMLElement) => { from.current = button; setMessage(""); setOpen(true); }, []);
  const shared = useMemo(() => data && { app, data, open: show }, [app, data, show]);
  return <Context.Provider value={shared}>
    {children}
    {data && <Dialog backDismiss open={open} onOpenChange={setOpen}>
      {open ? <DialogContent className="my-car" aria-describedby={undefined} {...focus}>
        <MyCarPanel data={data} begin={begin} message={message} onMessage={setMessage} title={title} />
      </DialogContent> : null}
    </Dialog>}
  </Context.Provider>;
}

const READS = [[Gauge, "주행 가능 거리와 누적 주행 거리"], [BatteryMedium, "배터리 잔량과 충전 상태(전기차)"], [TriangleAlert, "경고등"]] as const;
type Busy = "connect" | "refresh" | "disconnect" | "change" | null;

function MyCarPanel({ data, begin, message, onMessage, title }: {
  data: MyCarState; begin: () => Settle; message: string; onMessage: (text: string) => void; title: RefObject<HTMLHeadingElement | null>;
}) {
  const [busy, setBusy] = useState<Busy>(null);
  const { confirm, confirmation } = usePanelConfirm({ backDismiss: true });
  useEffect(() => {
    // 현대자동차 화면에서 뒤로 돌아오면 누르던 단추를 다시 쓸 수 있게 한다.
    const restore = (event: PageTransitionEvent) => { if (event.persisted) setBusy(null); };
    window.addEventListener("pageshow", restore);
    return () => window.removeEventListener("pageshow", restore);
  }, []);
  /** 한 번에 하나만 한다. 단추를 끄지 않아 초점이 사라지지 않는다. */
  async function run(kind: Exclude<Busy, null>, work: (show: Settle) => Promise<unknown>, fallback: string) {
    if (busy) return;
    setBusy(kind); onMessage("");
    const show = begin();
    try { await work(show); } catch (reason) { onMessage(failureOf(reason, fallback)); setBusy(null); if (gone(reason)) await show(null); return; }
    if (kind !== "connect") setBusy(null);
  }
  const connect = () => run("connect", async () => { window.location.assign(await myCar.connect()); }, "연결을 시작하지 못했습니다. 다시 시도해 주세요.");
  const change = (id: string, values: MyCarChange) =>
    void run("change", async show => show(await myCar.change(id, values)), "바꾸지 못했습니다. 다시 시도해 주세요.");
  async function disconnect() {
    if (!await confirm({ title: "연결을 끊을까요?", description: "저장한 차 정보도 지웁니다.", confirmLabel: "연결 끊기", destructive: true })) return;
    await run("disconnect", async show => {
      const revoked = await myCar.disconnect();
      await show(NO_CAR);
      if (!revoked) onMessage(NOT_REVOKED);
    }, "연결을 끊지 못했습니다. 다시 시도해 주세요.");
  }
  return <>
    <header className="my-car-head">
      <DialogClose asChild><button type="button" className="map-round" aria-label="내 차 닫기">
        <ArrowLeft className="my-car-back" aria-hidden="true" /><X className="my-car-x" aria-hidden="true" /></button></DialogClose>
      {/* 누를 수 없는 제목이다. 코드로만 초점을 받으므로 테두리를 그리지 않는다. */}
      <DialogTitle ref={title} tabIndex={-1} className="focus-visible:outline-0">내 차</DialogTitle>
    </header>
    <div className="my-car-body" aria-busy={busy !== null}>
      <p role="status" className="my-car-message">{message || noticeText(data)}</p>
      {data.state === "none" ? <NotConnected /> : <>
        {data.state === "expired" && <div className="my-car-expired">
          <strong>연결이 끊겼습니다</strong>
          <p>현대자동차 로그인이 만료됐습니다. 다시 연결하면 이어서 볼 수 있습니다.</p>
          <Button className="map-pill" data-primary="" loading={busy === "connect"} onClick={() => void connect()}>다시 연결</Button>
        </div>}
        {data.cars.map(car => <CarCard key={car.id} car={car} denied={data.notice === "consent"} waiting={busy !== null} onChange={change} />)}
        {hasNoCars(data) && <p>블루링크에 등록한 차가 없습니다.</p>}
        {data.cars.length > 0 && <p className="my-car-quiet">차가 시동을 끌 때 보낸 값입니다. 달리는 동안에는 바뀌지 않습니다.</p>}
      </>}
    </div>
    <footer className="my-car-foot">
      {data.state === "none" ? <>
        <Button className="map-pill" data-primary="" loading={busy === "connect"} onClick={() => void connect()}>현대자동차 계정으로 연결</Button>
        <p className="my-car-quiet">언제든 연결을 끊을 수 있습니다. 끊으면 차 정보도 지웁니다.</p>
      </> : <div>
        {data.state === "connected" && <Button className="map-pill" loading={busy === "refresh"}
          onClick={() => void run("refresh", show => reread(myCar, show), "새 값을 읽지 못했습니다. 잠시 뒤 다시 시도해 주세요.")}><RefreshCw aria-hidden="true" />다시 읽기</Button>}
        <Button className="map-pill" data-danger="" loading={busy === "disconnect"} onClick={() => void disconnect()}><Unlink aria-hidden="true" />연결 끊기</Button>
      </div>}
    </footer>
    {confirmation}
  </>;
}

function NotConnected() {
  return <>
    <h3>블루링크에 등록한 차를 연결하세요</h3>
    <DialogDescription>여행하는 날 주행 가능 거리를 보고, 충전소와 주유소를 바로 찾을 수 있습니다.</DialogDescription>
    <h4>읽는 정보</h4>
    <ul className="my-car-reads">{READS.map(([Icon, text]) => <li key={text}><Icon aria-hidden="true" />{text}</li>)}</ul>
    <h4>읽지 않는 정보</h4>
    <ul><li><MapPinOff aria-hidden="true" />차의 위치와 운행 기록</li></ul>
    <p className="my-car-quiet">차가 시동을 끌 때 보낸 값입니다. 달리는 동안에는 바뀌지 않습니다.</p>
  </>;
}

const Battery = ({ percent }: { percent: number }) => <span className="my-car-battery" aria-hidden="true"><i style={{ width: `${percent}%` }} /></span>;

/** 거리와 다른 때에 보낸 값의 기준 시각. */
function Other({ at, car }: { at: string | null; car: MyCar }) {
  const text = otherBasis(at, car);
  return text && <small>{text}</small>;
}

function CarCard({ car, denied, waiting, onChange }: {
  car: MyCar; denied: boolean; waiting: boolean; onChange: (id: string, values: MyCarChange) => void;
}) {
  return <section className="my-car-card" aria-label={car.name}>
    <div className="my-car-name"><h3>{car.name}</h3>
      {car.primary ? <span className="my-car-tag">대표 차</span>
        : <button type="button" className="my-car-link" aria-disabled={waiting || undefined} aria-label={`${car.name}, 대표 차로`} onClick={() => onChange(car.id, { primary: true })}>대표 차로</button>}
    </div>
    {car.range_km === null ? <>
      <p className="my-car-empty">{noRange(car)}</p>
      {!denied && !rangeFailed(car) && <p className="my-car-quiet">현대자동차가 값을 보내지 않았습니다. 오래 운행하지 않은 차는 값이 없을 수 있습니다. 차를 한 번 운행한 뒤 다시 읽어 주세요.</p>}
    </> : <>
      <p className="my-car-range">{km(car.range_km)}</p>
      <p className="my-car-quiet">주행 가능 거리, {basis(car.range_at)}</p>
    </>}
    {chargeable(car) && <div className="my-car-charge">
      <span>배터리</span> <b>{batteryText(car)}</b>
      {car.battery_percent !== null && <><Battery percent={car.battery_percent} /><Other at={car.battery_at} car={car} /></>}
    </div>}
    <dl>
      {chargeable(car) && <div><dt>충전</dt><dd>{chargeText(car)}{chargeKnown(car) && <Other at={car.charge_at} car={car} />}</dd></div>}
      {burnsFuel(car) && <div><dt><label htmlFor={`my-car-fuel-${car.id}`}>기름 종류</label></dt><dd>
        <select id={`my-car-fuel-${car.id}`} value={car.fuel ?? ""} aria-disabled={waiting || undefined}
          onChange={event => onChange(car.id, { fuel: (event.target.value || null) as MyCarFuel | null })}>
          <option value="">고르지 않음</option>
          {MY_CAR_FUELS.map(({ code, label }) => <option key={code} value={code}>{label}</option>)}
        </select></dd></div>}
      <div><dt>경고등</dt><dd data-state={warningTone(car)}>{warningText(car)}</dd></div>
      {car.odometer_km !== null && <div><dt>누적 주행 거리</dt><dd>{km(car.odometer_km)}<Other at={car.odometer_at} car={car} /></dd></div>}
    </dl>
  </section>;
}

/** 휴대폰의 지도 위 단추. 주유 경고등이 켜지면 색과 그림을 바꾼다. PC에서는 왼쪽 카드가 없는 동안(`alone`)에만 보인다. */
export function MyCarChip({ className, alone }: { className: string; alone?: boolean }) {
  const shared = useMyCar();
  const car = useMyCarFor();
  if (!shared) return null;
  const warn = shared.app === "fuel" && shared.data.state === "connected" && car !== undefined && lowFuel(car);
  const Icon = warn ? Fuel : shared.app === "ev" && car && car.battery_percent !== null && shared.data.state === "connected" ? BatteryMedium : CarFront;
  const text = chipText(shared.app, shared.data);
  return <button type="button" className={`my-car-chip ${className}`} data-alone={alone || undefined} data-warning={warn || undefined} aria-haspopup="dialog" onClick={event => shared.open(event.currentTarget)}>
    <Icon aria-hidden="true" />{text}{warn && <span className="sr-only">, 주유 경고등이 켜졌습니다</span>}</button>;
}

/** PC의 왼쪽 카드. */
export function MyCarCard() {
  const shared = useMyCar();
  if (!shared) return null;
  const { title, note, battery, warn } = cardText(shared.app, shared.data);
  const Icon = warn ? Fuel : battery !== null ? BatteryMedium : CarFront;
  return <button type="button" className="my-car-side" data-warning={warn || undefined} aria-haspopup="dialog" onClick={event => shared.open(event.currentTarget)}>
    <i className="my-car-icon" aria-hidden="true"><Icon /></i>
    <span><strong>{!title.startsWith("내 차") && <span className="sr-only">내 차 </span>}{title}</strong>{warn && <em>주유 경고등이 켜졌습니다</em>}<small>{note}</small>{battery !== null && <Battery percent={battery} />}</span>
    <ChevronRight aria-hidden="true" />
  </button>;
}

/** 충전소 상세의 내 차 칸. 거리는 내 위치에서 충전소까지의 직선거리다. */
export function MyCarStation({ distance }: { distance: string | null }) {
  const shared = useMyCar();
  const car = useMyCarFor();
  if (!shared || shared.data.state !== "connected" || !car || !chargeable(car) || (car.battery_percent === null && car.range_km === null)) return null;
  const values = [car.battery_percent === null ? null : `${car.battery_percent}%`, car.range_km === null ? null : km(car.range_km)].filter(Boolean).join(", ");
  return <div className="my-car-station"><CarFront aria-hidden="true" /><p>
    <strong>내 차 {values}</strong>
    {distance && <span>여기까지 직선거리 {distance}</span>}
    <small>{bothBasis(car)}</small>
  </p></div>;
}
