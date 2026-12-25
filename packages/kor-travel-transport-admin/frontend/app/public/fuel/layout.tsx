import type { Viewport } from "next";
import type { ReactNode } from "react";
import { PublicBackDismiss } from "@/components/public-back-dismiss";

export const viewport: Viewport = { width: "device-width", initialScale: 1, viewportFit: "cover" };

export default function PublicFuelLayout({ children }: { children: ReactNode }) {
  return <PublicBackDismiss>{children}</PublicBackDismiss>;
}
