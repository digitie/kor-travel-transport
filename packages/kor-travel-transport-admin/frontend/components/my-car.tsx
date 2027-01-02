"use client";

import { ArrowLeft, BatteryMedium, CarFront, ChevronRight, Fuel, Gauge, MapPinOff, RefreshCw, TriangleAlert, Unlink, X } from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { usePanelConfirm } from "@kor-travel/ui/confirm-dialog";

import { Dialog, DialogClose, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import {
  basis, burnsFuel, carFor, chargeable, chargeText, chipText, failureOf, km, lowFuel, MY_CAR_FUELS, myCar, returned, warningText,
  type MyCar, type MyCarChange, type MyCarFuel, type MyCarState,
} from "@/lib/my-car";
import "./public-map.css";
import "./my-car.css";

type App = "fuel" | "ev";
type Shared = { app: App; data: MyCarState; open: () => void };
const Context = createContext<Shared | null>(null);
/** 허용한 계정이 아니면 null이다. 부르는 쪽은 아무것도 그리지 않는다. */
export const useMyCar = () => useContext(Context);
/** 이 앱에서 볼 차. 연결하지 않았거나 차가 없으면 없다. */
export function useMyCarFor() {
  const shared = useMyCar();
  return shared && shared.data.state !== "none" ? carFor(shared.app, shared.data.cars) : undefined;
}
/** 저장한 값을 다시 쓰는 시간. 서버와 같다. */
const REUSE_MS = 10 * 60_000;

/** 값을 읽고 "내 차" 창을 맡는다. 없는 기능이면(404) 조용히 비워 둔다. */
export function MyCarProvider({ app, children }: { app: App; children: ReactNode }) {
  const [data, setData] = useState<MyCarState | null>(null);
  const [open, setOpen] = useState(false);
  const [message, setMessage] = useState("");
  // 지도가 주소를 고치기 전에 현대자동차에서 돌아온 값을 읽는다.
  const [back] = useState(() => typeof window === "undefined" ? null : returned(window.location.hash));
  const finishing = useRef<Promise<MyCarState> | null>(null);
  const readAt = useRef(0);
  useEffect(() => {
    let live = true;
    const show = (next: MyCarState) => { if (live) { readAt.current = Date.now(); setData(next); } };
    const read = () => myCar.read().then(show, () => { /* 쓸 수 없는 계정이거나 잠시 안 된다. 지도는 그대로 쓴다. */ });
    if (back) {
      window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
      if ("code" in back) {
        finishing.current ??= myCar.finish(back.code);
        void finishing.current.then(next => { show(next); if (live) setOpen(true); }, async reason => {
          await read();
          if (live) { setMessage(failureOf(reason, "현대자동차에 연결하지 못했습니다. 다시 시도해 주세요.")); setOpen(true); }
        });
      } else {
        void read().then(() => { if (live) { setMessage(back.error); setOpen(true); } });
      }
    } else void read();
    const again = () => {
      if (document.visibilityState === "visible" && readAt.current && Date.now() - readAt.current > REUSE_MS) void read();
    };
    document.addEventListener("visibilitychange", again);
    return () => { live = false; document.removeEventListener("visibilitychange", again); };
  }, [back]);
  const show = useCallback(() => { setMessage(""); setOpen(true); }, []);
  const shared = useMemo(() => data && { app, data, open: show }, [app, data, show]);
  return <Context.Provider value={shared}>
    {children}
    {data && <Dialog backDismiss open={open} onOpenChange={setOpen}>
      {open ? <DialogContent className="my-car" aria-describedby={undefined}>
        <MyCarPanel data={data} onChange={setData} message={message} onMessage={setMessage} />
      </DialogContent> : null}
    </Dialog>}
  </Context.Provider>;
}

const READS = [[Gauge, "주행 가능 거리와 누적 주행 거리"], [BatteryMedium, "배터리 잔량과 충전 상태(전기차)"], [TriangleAlert, "경고등"]] as const;
const NOTICES = {
  read_failed: "새 값을 읽지 못해 마지막 값을 보여 드립니다.",
  consent: "현대자동차에서 차 정보 제공에 동의해야 값을 볼 수 있습니다.",
};
type Busy = "connect" | "refresh" | "disconnect" | "change" | null;

function MyCarPanel({ data, onChange, message, onMessage }: {
  data: MyCarState; onChange: (next: MyCarState) => void; message: string; onMessage: (text: string) => void;
}) {
  const [busy, setBusy] = useState<Busy>(null);
  const { confirm, confirmation } = usePanelConfirm({ backDismiss: true });
  useEffect(() => {
    // 현대자동차 화면에서 뒤로 돌아오면 누르던 단추를 다시 쓸 수 있게 한다.
    const restore = (event: PageTransitionEvent) => { if (event.persisted) setBusy(null); };
    window.addEventListener("pageshow", restore);
    return () => window.removeEventListener("pageshow", restore);
  }, []);
  async function run(kind: Exclude<Busy, null>, work: () => Promise<unknown>, fallback: string) {
    if (busy) return;
    setBusy(kind); onMessage("");
    try { await work(); } catch (reason) { onMessage(failureOf(reason, fallback)); setBusy(null); return; }
    if (kind !== "connect") setBusy(null);
  }
  const connect = () => run("connect", async () => { window.location.assign(await myCar.connect()); }, "연결을 시작하지 못했습니다. 다시 시도해 주세요.");
  const change = (id: string, values: MyCarChange) =>
    void run("change", async () => onChange(await myCar.change(id, values)), "바꾸지 못했습니다. 다시 시도해 주세요.");
  async function disconnect() {
    if (!await confirm({ title: "연결을 끊을까요?", description: "저장한 차 정보도 지웁니다.", confirmLabel: "연결 끊기", destructive: true })) return;
    await run("disconnect", async () => { await myCar.disconnect(); onChange({ state: "none", notice: null, cars: [] }); }, "연결을 끊지 못했습니다. 다시 시도해 주세요.");
  }
  return <>
    <header className="my-car-head">
      <DialogClose asChild><button type="button" className="map-round" aria-label="내 차 닫기">
        <ArrowLeft className="my-car-back" aria-hidden="true" /><X className="my-car-x" aria-hidden="true" /></button></DialogClose>
      <DialogTitle>내 차</DialogTitle>
    </header>
    <div className="my-car-body" aria-busy={busy !== null}>
      <p role="status" className="my-car-message">{message || (data.state === "connected" && data.notice ? NOTICES[data.notice] : "")}</p>
      {data.state === "none" ? <NotConnected /> : <>
        {data.state === "expired" && <div className="my-car-expired">
          <strong>연결이 끊겼습니다</strong>
          <p>현대자동차 로그인이 만료됐습니다. 다시 연결하면 이어서 볼 수 있습니다.</p>
          <button type="button" className="map-pill" data-primary="" disabled={busy !== null} onClick={() => void connect()}>다시 연결</button>
        </div>}
        {data.cars.map(car => <CarCard key={car.id} car={car} disabled={busy !== null} onChange={change} />)}
        {!data.cars.length && <p>블루링크에 등록한 차가 없습니다.</p>}
        {data.cars.length > 0 && <p className="my-car-quiet">차가 시동을 끌 때 보낸 값입니다. 달리는 동안에는 바뀌지 않습니다.</p>}
      </>}
    </div>
    <footer className="my-car-foot">
      {data.state === "none" ? <>
        <button type="button" className="map-pill" data-primary="" disabled={busy !== null} onClick={() => void connect()}>현대자동차 계정으로 연결</button>
        <p className="my-car-quiet">언제든 연결을 끊을 수 있습니다. 끊으면 차 정보도 지웁니다.</p>
      </> : <div>
        {data.state === "connected" && <button type="button" className="map-pill" disabled={busy !== null} data-busy={busy === "refresh" || undefined}
          onClick={() => void run("refresh", async () => onChange(await myCar.refresh()), "새 값을 읽지 못했습니다. 잠시 뒤 다시 시도해 주세요.")}><RefreshCw aria-hidden="true" />다시 읽기</button>}
        <button type="button" className="map-pill" data-danger="" disabled={busy !== null} onClick={() => void disconnect()}><Unlink aria-hidden="true" />연결 끊기</button>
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
    <ul>{READS.map(([Icon, text]) => <li key={text}><Icon aria-hidden="true" />{text}</li>)}</ul>
    <h4>읽지 않는 정보</h4>
    <ul><li><MapPinOff aria-hidden="true" />차의 위치와 운행 기록</li></ul>
    <p className="my-car-quiet">차가 시동을 끌 때 보낸 값입니다. 달리는 동안에는 바뀌지 않습니다.</p>
  </>;
}

const Battery = ({ percent }: { percent: number }) => <span className="my-car-battery" aria-hidden="true"><i style={{ width: `${percent}%` }} /></span>;

function CarCard({ car, disabled, onChange }: {
  car: MyCar; disabled: boolean; onChange: (id: string, values: MyCarChange) => void;
}) {
  return <section className="my-car-card" aria-label={car.name}>
    <div className="my-car-name"><h3>{car.name}</h3>
      {car.primary ? <span className="my-car-tag">대표 차</span>
        : <button type="button" className="my-car-link" disabled={disabled} aria-label={`${car.name}, 대표 차로`} onClick={() => onChange(car.id, { primary: true })}>대표 차로</button>}
    </div>
    {car.range_km === null ? <>
      <p className="my-car-empty">주행 가능 거리 없음</p>
      <p className="my-car-quiet">현대자동차가 값을 보내지 않았습니다. 오래 운행하지 않은 차는 값이 없을 수 있습니다. 차를 한 번 운행한 뒤 다시 읽어 주세요.</p>
    </> : <>
      <p className="my-car-range">{km(car.range_km)}</p>
      <p className="my-car-quiet">주행 가능 거리, {basis(car.range_at)}</p>
    </>}
    {chargeable(car) && <div className="my-car-charge">
      {car.battery_percent === null ? <span>배터리 확인 안 됨</span> : <><span>배터리 {car.battery_percent}%</span><Battery percent={car.battery_percent} />
        {car.battery_at !== car.range_at && <small>{basis(car.battery_at)}</small>}</>}
    </div>}
    <dl>
      {chargeable(car) && <div><dt>충전</dt><dd>{chargeText(car)}</dd></div>}
      {burnsFuel(car) && <div><dt><label htmlFor={`my-car-fuel-${car.id}`}>기름 종류</label></dt><dd>
        <select id={`my-car-fuel-${car.id}`} value={car.fuel ?? ""} disabled={disabled}
          onChange={event => onChange(car.id, { fuel: (event.target.value || null) as MyCarFuel | null })}>
          <option value="">고르지 않음</option>
          {MY_CAR_FUELS.map(({ code, label }) => <option key={code} value={code}>{label}</option>)}
        </select></dd></div>}
      <div><dt>경고등</dt><dd data-state={!car.warnings ? "unknown" : car.warnings.length ? "on" : undefined}>{warningText(car.warnings)}</dd></div>
      {car.odometer_km !== null && <div><dt>누적 주행 거리</dt><dd>{km(car.odometer_km)}{car.odometer_at !== car.range_at && <small>{basis(car.odometer_at)}</small>}</dd></div>}
    </dl>
  </section>;
}

/** 휴대폰의 지도 위 단추. 주유 경고등이 켜지면 색과 그림을 바꾼다. */
export function MyCarChip({ className }: { className: string }) {
  const shared = useMyCar();
  const car = useMyCarFor();
  if (!shared) return null;
  const warn = shared.app === "fuel" && shared.data.state === "connected" && car !== undefined && lowFuel(car);
  const Icon = warn ? Fuel : shared.app === "ev" && car && car.battery_percent !== null && shared.data.state === "connected" ? BatteryMedium : CarFront;
  const text = chipText(shared.app, shared.data);
  return <button type="button" className={`my-car-chip ${className}`} data-warning={warn || undefined} aria-haspopup="dialog" onClick={shared.open}>
    <Icon aria-hidden="true" />{text}{warn && <span className="sr-only">, 주유 경고등이 켜졌습니다</span>}</button>;
}

/** PC의 왼쪽 카드. */
export function MyCarCard() {
  const shared = useMyCar();
  const car = useMyCarFor();
  if (!shared) return null;
  const { app, data } = shared;
  const live = data.state === "connected" && car !== undefined;
  const battery = app === "ev" && live ? car.battery_percent : null;
  const warn = app === "fuel" && live && lowFuel(car);
  const range = car?.range_km ?? null;
  const title = !live ? (data.state === "connected" ? "내 차" : chipText(app, data))
    : battery !== null ? `${battery}%${range === null ? "" : `, 주행 가능 ${km(range)}`}` : range === null ? "주행 가능 거리 없음" : `주행 가능 ${km(range)}`;
  const at = battery !== null && car ? car.battery_at : car?.range_at ?? null;
  const note = data.state === "none" ? "블루링크에 등록한 차를 연결하세요" : data.state === "expired" ? "다시 연결하면 이어서 볼 수 있습니다"
    : !car ? "블루링크에 등록한 차가 없습니다" : battery === null && range === null ? car.name : `${car.name}, ${basis(at)}`;
  return <button type="button" className="my-car-side" data-warning={warn || undefined} aria-haspopup="dialog" onClick={shared.open}>
    {warn ? <Fuel aria-hidden="true" /> : <CarFront aria-hidden="true" />}
    <span><strong><span className="sr-only">내 차 </span>{title}</strong>{warn && <em>주유 경고등이 켜졌습니다</em>}<small>{note}</small>{battery !== null && <Battery percent={battery} />}</span>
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
    <small>{basis(car.battery_percent === null ? car.range_at : car.battery_at)}</small>
  </p></div>;
}
