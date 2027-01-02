"use client";

import { failureNote } from "@/lib/failure-text";
import { ErrorText } from "@kor-travel/ui/request-id-note";
import type { MouseEvent } from "react";
import { ExternalLink, Navigation, Share2 } from "lucide-react";
import { DetailSheetBody, DetailSheetClose, DetailSheetHeader, DetailSheetTitle } from "@kor-travel/ui/detail-sheet";
import { directionsLinks, kakaoPlaceLink } from "@kor-travel/ui/map-directions";
import { MapFacts, MapRow, MapRows } from "@kor-travel/ui/map-shell";
import { byDistance, changedAt, distanceText, EV_SPEEDS, isMissing, isStale, itemOf, kilowatts, publicEvError, speedMix, statusNote, type EvCharger, type EvDetail } from "@/lib/public-ev";
import type { Loaded } from "@/lib/use-public-ev";
import { MyCarStation } from "./my-car";
import { SpeedMark, UpdateInfo } from "./public-ev-parts";

const UNKNOWN = "알 수 없음";

function ChargerRow({ charger, stale, now }: { charger: EvCharger; stale: boolean; now: number }) {
  const changed = changedAt(charger.updated, now);
  return <MapRow mark={<SpeedMark speed={charger.speed} />} title={`${charger.id}번, ${stale ? "상태 확인 안 됨" : (charger.status !== "9" && charger.status_name) || UNKNOWN}`}
    aside={charger.kw === null ? null : kilowatts(charger.kw)}
    lines={[`${charger.kind_name ?? "충전 방식 알 수 없음"}${changed ? `, 상태가 바뀐 시각 ${changed}` : ""}`]} />;
}

/** 이름 위의 가장 빠른 속도와 출력. 색은 지도 표식과 같다. */
function SpeedTag({ data }: { data: EvDetail }) {
  const speed = itemOf(data)?.speed ?? null;
  const name = EV_SPEEDS.find(item => item.speed === speed)?.name;
  const power = data.item.max_kw;
  return <span className="ev-speed-tag"><SpeedMark speed={speed} />{[name, power === null ? null : kilowatts(power)].filter(Boolean).join(" ") || `충전 속도 ${UNKNOWN}`}</span>;
}

const stationName = ({ item }: EvDetail) => item.name || item.station_id;

function Station({ data, now, me, onShare }: { data: EvDetail; now: number; me: [number, number] | null; onShare: (name: string) => void }) {
  const { item: station, status_received_at } = data;
  const stale = isStale(status_received_at, now);
  const place = itemOf(data);
  const name = stationName(data);
  return <>
    <DetailSheetBody>
      <p className="ev-waiting">{stale ? `총 ${station.total}대` : <><b>대기 {station.available}대</b> / 총 {station.total}대</>}</p>
      <div className="kt-map-actions">
        {place ? <>
          <a className="map-pill" data-primary="" href={directionsLinks({ ...place, name }, { appName: "" }).kakao} target="_blank" rel="noopener noreferrer"><Navigation aria-hidden="true" />길찾기<span className="sr-only"> (새 창)</span></a>
          <a className="map-pill" href={kakaoPlaceLink({ ...place, name })} target="_blank" rel="noopener noreferrer"><ExternalLink aria-hidden="true" />카카오맵<span className="sr-only"> (새 창)</span></a>
        </> : null}
        <button type="button" className="map-pill" onClick={() => onShare(name)}><Share2 aria-hidden="true" />공유</button>
      </div>
      <MyCarStation distance={place && me ? distanceText(byDistance([place], me)[0].meters) : null} />
      <MapFacts items={[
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
  </>;
}

/** 아직 못 받았거나 받지 못한 상세. */
function Pending({ loaded }: { loaded: Loaded<EvDetail> }) {
  const missing = isMissing(loaded.error);
  // 다시 묻는 동안 단추가 사라지므로 초점을 상세 창으로 먼저 옮긴다.
  const again = (event: MouseEvent<HTMLElement>) => {
    event.currentTarget.closest<HTMLElement>('[role="dialog"]')?.focus({ preventScroll: true });
    loaded.retry();
  };
  return <DetailSheetBody>
    <div className="kt-map-state" role={loaded.error ? "alert" : "status"}>
      <p>{missing ? "주소가 바뀌었거나 없는 충전소입니다." : loaded.error ? <ErrorText>{failureNote(publicEvError(loaded.error), loaded.error)}</ErrorText> : "불러오는 중입니다."}</p>
      {loaded.error && !missing ? <button type="button" className="map-pill" onClick={again}>다시 시도</button> : null}
    </div>
  </DetailSheetBody>;
}

export function StationDetail({ loaded, name, now, me = null, onShare }: { loaded: Loaded<EvDetail>; name?: string; now: number; me?: [number, number] | null; onShare: (name: string) => void }) {
  const data = loaded.fresh ? loaded.data : null;
  // 머리글은 하나만 둔다. 기다리는 동안 닫기에 둔 초점이 상세가 도착해도 남고, 제목은 늘 있어 초점을 받은 창이 무엇인지 읽힌다.
  return <>
    <DetailSheetHeader>
      <div className="ev-station-title">
        {data ? <SpeedTag data={data} /> : null}
        <DetailSheetTitle tabIndex={data ? 0 : undefined}>{data ? stationName(data) : isMissing(loaded.error) ? "찾을 수 없습니다" : name ?? "충전소"}</DetailSheetTitle>
      </div>
      {data && <UpdateInfo note={statusNote(data.status_received_at, now)} />}
      <DetailSheetClose />
    </DetailSheetHeader>
    {data ? <Station data={data} now={now} me={me} onShare={onShare} /> : <Pending loaded={loaded} />}
  </>;
}
