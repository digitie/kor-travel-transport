"use client";

import { Copy, Navigation, Share2 } from "lucide-react";
import { useCallback, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { buttonVariants } from "@/components/ui/button-variants";
import { Input } from "@/components/ui/input";
import { stationMapLinks, type FuelStationDestination } from "@/lib/fuel-station-links";

export function StationAddressActions({ station }: { station: FuelStationDestination }) {
  const address = station.address?.trim() ?? "";
  const [routesOpen, setRoutesOpen] = useState(false);
  const routesId = useId();
  return <div className="flex min-w-0 flex-wrap items-start gap-2" role="group" aria-label={`${station.name} 주소와 길찾기`}>
    <AddressButtons key={JSON.stringify([station.name, address])} name={station.name} address={address} />
    <Button type="button" size="sm" variant="outline" className="min-h-11" aria-expanded={routesOpen} aria-controls={routesId} onClick={() => setRoutesOpen(open => !open)}><Navigation aria-hidden="true" />길찾기</Button>
    <div id={routesId} hidden={!routesOpen} className="station-routes order-last w-full">
      <div className="flex flex-wrap gap-2">
        {stationMapLinks(station).map(link => <span key={link.label} className="inline-flex flex-wrap items-center gap-2">
          <a className={buttonVariants({ variant: "outline", size: "sm", className: "min-h-11" })}
            href={link.url} target={link.url.startsWith("https:") ? "_blank" : undefined} rel="noopener noreferrer">{link.label}</a>
          {link.fallback && <a className="inline-flex min-h-11 items-center underline" href={link.fallback} target="_blank" rel="noopener noreferrer">웹 지도</a>}
        </span>)}
      </div>
    </div>
  </div>;
}

function selectAddress(input: HTMLInputElement | null) {
  input?.focus();
  input?.select();
}

function AddressButtons({ name, address }: { name: string; address: string }) {
  const [notice, setNotice] = useState("");
  const [manualCopy, setManualCopy] = useState(false);
  const addressInput = useRef<HTMLInputElement>(null);
  const mountAddressInput = useCallback((element: HTMLInputElement | null) => {
    addressInput.current = element;
    selectAddress(element);
  }, []);
  const [pending, setPending] = useState<"copy" | "share" | null>(null);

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

  async function share() {
    const data = { title: name, text: address };
    setManualCopy(false);
    setPending("share");
    try {
      if (!navigator.share || (navigator.canShare && !navigator.canShare(data))) {
        setNotice("이 브라우저는 주소 공유를 지원하지 않습니다. 주소 복사를 이용해 주세요.");
        return;
      }
      await navigator.share(data);
      setNotice("주소를 공유했습니다.");
    } catch (error) {
      setNotice(error && typeof error === "object" && "name" in error && error.name === "AbortError"
        ? "공유를 취소했습니다."
        : "공유창을 열지 못했습니다. 주소 복사를 이용해 주세요.");
    } finally {
      setPending(null);
    }
  }

  return <>
    <Button type="button" size="sm" className="min-h-11" loading={pending === "share"} disabled={!address || pending === "copy"} disabledReason={!address ? "주소 미제공" : undefined} onClick={share}><Share2 aria-hidden="true" />주소 공유</Button>
    <Button type="button" size="sm" className="min-h-11" variant="outline" loading={pending === "copy"} disabled={!address || pending === "share"} disabledReason={!address ? "주소 미제공" : undefined} onClick={copy}><Copy aria-hidden="true" />주소 복사</Button>
    {!address && <span className="order-last w-full text-sm text-text-secondary">주소 미제공</span>}
    <span aria-live="polite" className="order-last w-full text-sm text-text-secondary empty:sr-only">{notice}</span>
    {manualCopy && <Input className="order-last" readOnly aria-label="복사할 주유소 주소" value={address} ref={mountAddressInput} />}
  </>;
}
