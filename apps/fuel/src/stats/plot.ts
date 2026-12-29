export type Sample = { day: string; value: number | null };
export type Dot = { x: number; y: number; index: number };

const time = (day: string) => Date.parse(day + "T00:00:00Z");

export function plot(
  series: Sample[][],
  width: number,
  height: number,
  gap: number,
) {
  const samples = series
    .flat()
    .filter(
      (s) =>
        s.value != null &&
        Number.isFinite(s.value) &&
        Number.isFinite(time(s.day)),
    );
  if (!samples.length) return null;
  const values = samples.map((s) => s.value!);
  const start = Math.min(...samples.map((s) => time(s.day)));
  const end = Math.max(...samples.map((s) => time(s.day)));
  const low = Math.min(...values);
  const high = Math.max(...values);
  const pad = Math.max(1, (high - low) / 10);
  const min = Math.floor(low - pad);
  const max = Math.ceil(high + pad);
  const lines = series.map((rows) => {
    const runs: Dot[][] = [];
    let previous = -Infinity;
    rows.forEach(({ day, value }, index) => {
      const t = time(day);
      if (value == null || !Number.isFinite(value) || !Number.isFinite(t)) {
        previous = -Infinity;
        return;
      }
      if (t - previous > gap * 86400000) runs.push([]);
      runs[runs.length - 1]!.push({
        x: end === start ? width / 2 : (width * (t - start)) / (end - start),
        y: (height * (max - value)) / (max - min),
        index,
      });
      previous = t;
    });
    return runs;
  });
  return { min, max, start, end, lines };
}

export function nearest(dots: Dot[], x: number) {
  return dots.reduce<Dot | undefined>(
    (best, d) => (!best || Math.abs(x - d.x) < Math.abs(x - best.x) ? d : best),
    undefined,
  )?.index;
}

export function difference(value: number, baseline: number) {
  return Math.round((value - baseline) * 100) / 100;
}
