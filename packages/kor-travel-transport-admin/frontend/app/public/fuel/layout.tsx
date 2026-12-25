import type { ReactNode } from "react";
import { PublicBackDismiss } from "@/components/public-back-dismiss";

export default function PublicFuelLayout({ children }: { children: ReactNode }) {
  return <PublicBackDismiss>{children}</PublicBackDismiss>;
}
