"use client";

import { failureNote } from "@/lib/failure-text";
import { ErrorText } from "@kor-travel/ui/request-id-note";
import type { MouseEvent } from "react";
import { XIcon } from "lucide-react";
import { DetailSheetBody, DetailSheetClose, DetailSheetHeader, DetailSheetTitle } from "@kor-travel/ui/detail-sheet";
import { directionsLinks, kakaoPlaceLink } from "@kor-travel/ui/map-directions";
import { MapFacts, MapRow, MapRows } from "@kor-travel/ui/map-shell";
import { changedAt, isMissing, isStale, itemOf, kilowatts, publicEvError, speedLabel, speedMix, statusNote, type EvCharger, type EvDetail } from "@/lib/public-ev";
import type { Loaded } from "@/lib/use-public-ev";
import { buttonVariants } from "./ui/button-variants";
import { SpeedMark } from "./public-ev-parts";

const BUTTON = buttonVariants({ variant: "outline" }) + " h-11 px-4 font-semibold";
const UNKNOWN = "알 수 없음";

function ChargerRow({ charger, stale, now }: { charger: EvCharger; stale: boolean; now: number }) {
  const changed = changedAt(charger.updated, now);
  return <MapRow mark={<SpeedMark speed={charger.speed} />} title={`${charger.id}번, ${stale ? "상태 확인 안 됨" : (charger.status !== "9" && charger.status_name) || UNKNOWN}`}
    aside={charger.kw === null ? null : kilowatts(charger.kw)}
    lines={[`${charger.kind_name ?? "충전 방식 알 수 없음"}${changed ? `, 상태가 바뀐 시각 ${changed}` : ""}`]} />;
}

function Station({ data, now, onShare }: { data: EvDetail; now: number; onShare: (name: string) => void }) {
  const { item: station, status_received_at } = data;
  const stale = isStale(status_received_at, now);
  const place = itemOf(data);
  const name = station.name || station.station_id;
  return <>
    <DetailSheetHeader>
      <div><span className="kt-map-tag">{speedLabel(place?.speed ?? null)}</span><DetailSheetTitle>{name}</DetailSheetTitle></div>
    </DetailSheetHeader>
    <DetailSheetBody>
      <div className="kt-map-actions">
        {place ? <>
          <a className={BUTTON} href={directionsLinks({ ...place, name }, { appName: "" }).kakao} target="_blank" rel="noopener noreferrer">길찾기<span className="sr-only"> (새 창)</span></a>
          <a className={BUTTON} href={kakaoPlaceLink({ ...place, name })} target="_blank" rel="noopener noreferrer">카카오맵<span className="sr-only"> (새 창)</span></a>
        </> : null}
        <button type="button" className={BUTTON} onClick={() => onShare(name)}>공유</button>
      </div>
      <MapFacts items={[
        stale ? ["충전기", `총 ${station.total}대`] : ["대기", <><b>{station.available}대</b> / 총 {station.total}대</>],
        ["최대 출력", kilowatts(station.max_kw)],
        ["충전 속도", speedMix(station.chargers)],
        ["이용 시간", station.hours || "정보 없음"],
        ["운영사", station.operator || "정보 없음"],
        ["주소", station.address || "정보 없음"],
        ["충전소 ID", station.station_id],
      ]} />
      <h3 className="kt-map-section">충전기 {station.total}대</h3>
      <MapRows>{station.chargers.map(charger => <ChargerRow key={charger.id} charger={charger} stale={stale} now={now} />)}</MapRows>
    </DetailSheetBody>
    <p className="kt-map-shell-foot"><span>{statusNote(status_received_at, now)}</span></p>
  </>;
}

/** 아직 못 받았거나 받지 못한 상세. 제목은 늘 있어야 초점을 받은 창이 무엇인지 읽힌다. */
function Pending({ loaded, name }: { loaded: Loaded<EvDetail>; name?: string }) {
  const missing = isMissing(loaded.error);
  // 다시 묻는 동안 단추가 사라지므로 초점을 상세 창으로 먼저 옮긴다.
  const again = (event: MouseEvent<HTMLElement>) => {
    event.currentTarget.closest<HTMLElement>('[role="dialog"]')?.focus({ preventScroll: true });
    loaded.retry();
  };
  return <>
    <DetailSheetHeader>
      <div><DetailSheetTitle>{missing ? "찾을 수 없습니다" : name ?? "충전소"}</DetailSheetTitle></div>
    </DetailSheetHeader>
    <DetailSheetBody>
      <div className="kt-map-state" role={loaded.error ? "alert" : "status"}>
        <p>{missing ? "주소가 바뀌었거나 없는 충전소입니다." : loaded.error ? <ErrorText>{failureNote(publicEvError(loaded.error), loaded.error)}</ErrorText> : "불러오는 중입니다."}</p>
        {loaded.error && !missing ? <button type="button" className={BUTTON} onClick={again}>다시 시도</button> : null}
      </div>
    </DetailSheetBody>
  </>;
}

export function StationDetail({ loaded, name, now, onShare }: { loaded: Loaded<EvDetail>; name?: string; now: number; onShare: (name: string) => void }) {
  return <>
    {/* 머리글은 8px만 움직여도 끌기로 보고 누름을 버린다. 닫기는 그 밖에 두어 손가락이 흔들려도 닫히게 한다. */}
    <DetailSheetClose className={buttonVariants({ variant: "outline" }) + " ev-close"}><XIcon aria-hidden="true" />닫기</DetailSheetClose>
    {loaded.fresh && loaded.data ? <Station data={loaded.data} now={now} onShare={onShare} /> : <Pending loaded={loaded} name={name} />}
  </>;
}
