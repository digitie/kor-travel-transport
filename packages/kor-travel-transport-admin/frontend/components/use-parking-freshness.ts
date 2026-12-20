import { useEffect, useState } from "react";

export function useParkingFreshness(at: string | null | undefined, refresh: () => void) {
  const [freshAt, setFreshAt] = useState<string>();
  useEffect(() => {
    const remaining = Date.parse(at ?? "") + 600_000 - Date.now();
    if (!(remaining > 0)) {
      setFreshAt(undefined);
      return;
    }
    setFreshAt(at ?? undefined);
    const timer = window.setTimeout(() => setFreshAt(undefined), remaining);
    return () => window.clearTimeout(timer);
  }, [at]);
  useEffect(() => {
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, [refresh]);
  return !!at && freshAt === at;
}
