// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Youn-sok Choi (digitie)
import { BusFront, CircleDot, Clock3, MapPin, Ship, TrainFront, TrainFrontTunnel } from "lucide-react";
import type { CSSProperties, ReactNode } from "react";
import type { Place } from "@/lib/journey";
import { railLines } from "@/lib/rail-line-style";
import { Button } from "./ui/button";
import { buttonVariants } from "./ui/button-variants";

const modes = {
  rail: { label: "일반철도", Icon: TrainFront },
  metro: { label: "도시철도", Icon: TrainFrontTunnel },
  bus: { label: "버스터미널", Icon: BusFront },
  ferry: { label: "여객선 항구", Icon: Ship },
};

export function transitMode(place: Place) {
  if (place.kind === "rail_station") return place.source === "korail_public_guide" ? "rail" : "metro";
  if (place.kind === "bus_terminal") return "bus";
  if (place.kind === "ferry_port") return "ferry";
  return null;
}

/** 마커의 접근 이름과 제목에는 모든 노선명이 있다. 긴 환승역도 지도에서 차지하는 폭은 제한한다. */
export function RailMapLabel({ place }: { place: Place }) {
  const mode = transitMode(place) === "rail" ? "rail" : "metro";
  const { Icon } = modes[mode];
  const lines = place.line_names.length ? railLines(place) : [];
  return <span className="rail-map-label" data-mode={mode} aria-hidden="true">
    <span className="rail-map-symbol"><Icon size={16} strokeWidth={2.25} /></span>
    <span className="rail-map-name">{place.name}</span>
    {lines.length > 0 && <span className="rail-map-lines">
      {lines.slice(0, 2).map(line => <span key={line.name} className="rail-line-badge"
        style={{ "--rail-line-color": line.color } as CSSProperties}>{line.label}</span>)}
      {lines.length > 2 && <span>+{lines.length - 2}</span>}
    </span>}
  </span>;
}

export function TransitHeading({ place, title }: { place: Place; title?: ReactNode }) {
  const mode = transitMode(place);
  if (!mode) return null;
  const { Icon, label } = modes[mode];
  return <div className="transit-heading" data-mode={mode}>
    <span className="transit-kind"><Icon size={16} aria-hidden="true" />{label}</span>
    <h2>{title ?? place.name}</h2>
  </div>;
}

type EndpointActionsProps = {
  rail?: boolean;
  disabled?: boolean;
  changeDeparture?: boolean;
  changeArrival?: boolean;
  onDeparture: () => void;
  onArrival: () => void;
};

export function EndpointActions({ rail, disabled, changeDeparture, changeArrival, onDeparture, onArrival }: EndpointActionsProps) {
  return <div className="transit-actions">
    <Button type="button" disabled={disabled} onClick={onDeparture}>
      <CircleDot aria-hidden="true" />{rail ? "출발로 지정" : changeDeparture ? "출발지 변경" : "출발지로 선택"}
    </Button>
    <Button type="button" variant="outline" disabled={disabled} onClick={onArrival}>
      <MapPin aria-hidden="true" />{rail ? "도착으로 지정" : changeArrival ? "도착지 변경" : "도착지로 선택"}
    </Button>
  </div>;
}

export function TimetableLink({ href, children }: { href: string; children: ReactNode }) {
  return <a className={buttonVariants({ variant: "outline" }) + " transit-timetable-link"} href={href}>
    <Clock3 aria-hidden="true" />{children}
  </a>;
}

export function BusRouteSummary({ departure, arrival, date }: { departure?: string; arrival?: string; date: string }) {
  return <div className="transit-route">
    <dl aria-label="선택한 경로" aria-live="polite">
      <div><dt>출발</dt><dd>{departure || "미선택"}</dd></div>
      <div><dt>도착</dt><dd>{arrival || "미선택"}</dd></div>
    </dl>
    <TimetableLink href="#bus-departures">{date} 시간표 보기</TimetableLink>
  </div>;
}
