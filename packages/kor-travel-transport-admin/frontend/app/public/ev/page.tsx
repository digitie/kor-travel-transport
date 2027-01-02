import type { Metadata, Viewport } from "next";
import { notFound } from "next/navigation";
import { MyCarProvider } from "@/components/my-car";
import { PublicEv } from "@/components/public-ev";

export const dynamic = "force-dynamic";
export const metadata: Metadata = {
  title: { absolute: "전기차 충전소 지도" },
  description: "지도에서 전기차 충전소를 찾고 충전 속도와 대기 중인 충전기 수를 확인하세요.",
};

export const viewport: Viewport = { width: "device-width", initialScale: 1, viewportFit: "cover" };

export default function PublicEvPage() {
  if (process.env.TRANSPORT_UI_MODE !== "ev") notFound();
  return <MyCarProvider app="ev"><PublicEv /></MyCarProvider>;
}
