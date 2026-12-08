"use client";

import { CarFront, Copy, Navigation, Share2 } from "lucide-react";
import { useCallback, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { buttonVariants } from "@/components/ui/button-variants";
import { Input } from "@/components/ui/input";
import { stationAppShare, stationMapLinks, type FuelStationDestination } from "@/lib/fuel-station-links";

/** 길찾기 앱 목록은 MCP 위젯과 함께 쓰며, 이 화면은 Apple 지도를 뺀다. myHyundai: 길찾기 목록에 마이현대도 둔다(따로 공유 카드가 있는 화면은 끈다). */
export function StationAddressActions({ station, myHyundai = false }: { station: FuelStationDestination; myHyundai?: boolean }) {
  const address = station.address?.trim() ?? "";
  return <div className="flex min-w-0 flex-wrap items-start gap-2" role="group" aria-label={`${station.name} 주소와 길찾기`}>
    <StationActions key={JSON.stringify([station.name, address])} station={station} address={address} myHyundai={myHyundai} />
  </div>;
}

function selectAddress(input: HTMLInputElement | null) {
  input?.focus();
  input?.select();
}

function StationActions({ station, address, myHyundai }: { station: FuelStationDestination; address: string; myHyundai: boolean }) {
  const [routesOpen, setRoutesOpen] = useState(false);
  const routesId = useId();
  const [notice, setNotice] = useState("");
  const [manualCopy, setManualCopy] = useState(false);
  const addressInput = useRef<HTMLInputElement>(null);
  const mountAddressInput = useCallback((element: HTMLInputElement | null) => {
    addressInput.current = element;
    selectAddress(element);
  }, []);
  const [pending, setPending] = useState<"copy" | "share" | "myHyundai" | null>(null);

  async function copy() {
    setPending("copy");
    try {
      await navigator.clipboard.writeText(address);
      setManualCopy(false);
      setNotice("주소를 복사했습니다.");
    } catch {
      selectAddress(addressInput.current);
      setManualCopy(true);
      setNotice("아래 주소를 선택해서 복사해 주세요.");
    } finally {
      setPending(null);
    }
  }

  async function share(target: "share" | "myHyundai") {
    // 마이현대는 공개 전용 링크가 없어, 장소 링크를 휴대폰 공유창에 보내고 앱을 고르게 한다.
    const data = target === "share" ? { title: station.name, text: address } : stationAppShare(station);
    setManualCopy(false);
    setPending(target);
    if (target === "myHyundai") setNotice("공유창에서 마이현대를 선택해 주세요.");
    try {
      if (!navigator.share || (navigator.canShare && !navigator.canShare(data))) {
        setNotice("이 브라우저는 주소 공유를 지원하지 않습니다. 주소 복사를 이용해 주세요.");
        return;
      }
      await navigator.share(data);
      setNotice(target === "share" ? "주소를 공유했습니다." : "공유창에 위치를 전달했습니다.");
    } catch (error) {
      setNotice(error && typeof error === "object" && "name" in error && error.name === "AbortError"
        ? "공유를 취소했습니다."
        : "공유창을 열지 못했습니다. 주소 복사를 이용해 주세요.");
    } finally {
      setPending(null);
    }
  }

  return <>
    <Button type="button" size="sm" className="min-h-11" loading={pending === "share"} disabled={!address || (pending !== null && pending !== "share")} disabledReason={!address ? "주소 미제공" : undefined} onClick={() => share("share")}><Share2 aria-hidden="true" />주소 공유</Button>
    <Button type="button" size="sm" className="min-h-11" variant="outline" loading={pending === "copy"} disabled={!address || (pending !== null && pending !== "copy")} disabledReason={!address ? "주소 미제공" : undefined} onClick={copy}><Copy aria-hidden="true" />주소 복사</Button>
    <Button type="button" size="sm" variant="outline" className="min-h-11" aria-expanded={routesOpen} aria-controls={routesId} onClick={() => setRoutesOpen(open => !open)}><Navigation aria-hidden="true" />길찾기</Button>
    <div id={routesId} hidden={!routesOpen} className="station-routes order-last w-full">
      <div className="flex flex-wrap gap-2">
        {stationMapLinks(station).filter(link => link.label !== "Apple 지도").map(link => <a key={link.label} className={buttonVariants({ variant: "outline", size: "sm", className: "min-h-11" })}
          href={link.url} target={link.url.startsWith("https:") ? "_blank" : undefined} rel="noopener noreferrer">{link.label}</a>)}
        {myHyundai && <Button type="button" size="sm" className="min-h-11" variant="outline" loading={pending === "myHyundai"} disabled={pending !== null && pending !== "myHyundai"} title="휴대폰 공유창에서 마이현대를 선택합니다." onClick={() => share("myHyundai")}><CarFront aria-hidden="true" />마이현대</Button>}
      </div>
    </div>
    {!address && <span className="order-last w-full text-sm text-text-secondary">주소 미제공</span>}
    <span aria-live="polite" className="order-last w-full text-sm text-text-secondary empty:sr-only">{notice}</span>
    {manualCopy && <Input className="order-last" readOnly aria-label="복사할 주유소 주소" value={address} ref={mountAddressInput} />}
  </>;
}
