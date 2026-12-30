import { PAGE_HEADINGS } from "@/components/admin-nav";
import { PageHeader } from "@/components/admin-shell";
import { RailTimetableWorkbench } from "@/components/rail-timetable-workbench";

export default async function Page({searchParams}:{searchParams:Promise<{mode?:string;station?:string;day_code?:string;departure?:string;view?:string;guide_id?:string;guide_name?:string;guide_role?:string}>}) {
  const params=await searchParams;
  const period = params.day_code === "7" || params.day_code === "8" || params.day_code === "9" ? params.day_code : "";
  return <><PageHeader {...PAGE_HEADINGS["/rail/timetable"]}/><RailTimetableWorkbench mode={params.mode==="metro"?"metro":"general"} stationId={typeof params.station === "string" ? params.station : undefined} initialPeriod={period} departureName={typeof params.departure === "string" ? params.departure : undefined} initialStationIntent={typeof params.guide_id==="string"&&params.guide_id&&typeof params.guide_name==="string"&&params.guide_name&&(params.guide_role==="departure"||params.guide_role==="arrival")?{role:params.guide_role,station:{provider:"korail_public_guide",provider_id:params.guide_id,name:params.guide_name}}:undefined} initialView={params.view==="ends"?"ends":"all"}/></>;
}
