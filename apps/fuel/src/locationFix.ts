import type { Coord } from "./model";
type Fix = {
  timestamp: number;
  coords: { longitude: number; latitude: number; accuracy: number | null };
};
export function localFix(
  fix: Fix | null,
  now: number,
  cached = false,
): Coord | undefined {
  if (
    !fix ||
    !Number.isFinite(fix.timestamp) ||
    now - fix.timestamp > (cached ? 60000 : 30000) ||
    fix.timestamp > now + 5000
  )
    return;
  const { longitude: x, latitude: y, accuracy } = fix.coords;
  if (cached && (accuracy === null || accuracy > 250)) return;
  return x >= 124 && x <= 132 && y >= 32 && y <= 39.5 ? [x, y] : undefined;
}
