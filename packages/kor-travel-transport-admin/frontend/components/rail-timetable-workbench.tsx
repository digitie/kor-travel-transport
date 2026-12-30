"use client";
import { failureNote } from "@/lib/failure-text";
import { ErrorText } from "@kor-travel/ui/request-id-note";
import Link from "next/link";
import { useEffect, useId, useState } from "react";
import { transportGet, type Place } from "@/lib/journey";
import type { GeneralRailStationIntent } from "./general-rail-guide";
import { GeneralRailJourney } from "./general-rail-journey";
import { MetroStationDetail } from "./metro-station-detail";
import { RailStationPicker } from "./rail-station-picker";
import { Button } from "./ui/button";

type WorkbenchProps = {mode:"general"|"metro";stationId?:string;initialPeriod?:string;departureName?:string;initialView:"all"|"ends";initialStationIntent?:GeneralRailStationIntent};

export function RailTimetableWorkbench(props: WorkbenchProps) {
  const { mode, departureName, initialStationIntent, initialView } = props;
  return <div className="rail-timetable-page">
    <nav className="rail-timetable-nav" aria-label="시간표 종류"><span className="ktt-segmented"><Link aria-current={mode === "general" ? "page" : undefined} href="/rail/timetable?mode=general">철도</Link><Link aria-current={mode === "metro" ? "page" : undefined} href="/rail/timetable?mode=metro">도시철도</Link></span><Link className="inline-link text-sm font-medium" href={mode === "general" ? "/rail" : "/rail/metro"}>역 지도</Link></nav>
    {mode === "general" ? <GeneralRailJourney key={JSON.stringify(initialStationIntent ?? departureName)} initialDepartureName={departureName} initialStationIntent={initialStationIntent} /> : <MetroWorkbench key={JSON.stringify([props.stationId, props.initialPeriod, initialView])} {...props} />}
  </div>;
}

function MetroWorkbench(props: WorkbenchProps) {
  const state = useRailWorkbench(props);
  const { id, stations, selected, setSelectedId } = state;
  return <>
    <RailStationPicker
      id={id + "-station"} label="역·노선"
      stations={(stations ?? []).map(row => ({
        station_id: String(row.id),
        station_name: [row.name, row.line_names.join(" · "), row.subtitle].filter(Boolean).join(" · "),
      }))}
      value={selected ? { station_id: String(selected.id), station_name: selected.name } : null}
      onChange={station => setSelectedId(station?.station_id ?? "")}
      disabled={!stations}
    />
    <MetroTimetableResult state={state} initialView={props.initialView} initialPeriod={props.initialPeriod} />
  </>;
}

function MetroTimetableResult({ state, initialView, initialPeriod }: {
  state: ReturnType<typeof useRailWorkbench>;
} & Pick<WorkbenchProps, "initialView" | "initialPeriod">) {
  const { failed, setRevision, stations, selected, selectedId, linked } = state;
  if (failed) return <p role="alert"><ErrorText>{failed}</ErrorText> <Button variant="outline" onClick={() => setRevision(v => v + 1)}>다시 조회</Button></p>;
  if (!stations) return <p role="status">역 목록 조회 중…</p>;
  if (selected) return <MetroStationDetail key={selected.id} station={selected} timetablePage initialView={initialView} initialPeriod={linked ? initialPeriod : ""} />;
  if (selectedId) return <p role="alert">선택한 역이 현재 노선 목록에 없습니다. 역을 다시 선택해 주세요.</p>;
  return <p className="quiet">역을 선택해 저장 시간표를 확인하세요.</p>;
}

function useRailWorkbench({ stationId }: WorkbenchProps) {
  const id=useId();
  const [stations,setStations]=useState<Place[]|null>(null),[failed,setFailed]=useState(""),[revision,setRevision]=useState(0);
  const [choice, setChoice] = useState<string | null>(null);
  const selectedId = choice ?? stationId ?? "";
  useEffect(()=>{
    const controller=new AbortController();
    transportGet<{items:Place[]}>("transport/rail/stations",controller.signal).then(data=>{if(!controller.signal.aborted){setStations(data.items);setFailed("");}}).catch((reason:unknown)=>{if(!controller.signal.aborted)setFailed(failureNote("역 목록 조회 실패",reason));});
    return()=>controller.abort();
  },[revision]);
  const selected=stations?.find(row=>String(row.id)===selectedId);
  return {id,stations,failed,setRevision,selectedId,setSelectedId:setChoice,selected,linked:choice===null};
}
