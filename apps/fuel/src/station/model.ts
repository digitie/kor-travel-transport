export function gradeFor(
  data:
    | {
        station: {
          station_id: number;
          product_grades?: Comparison[];
          comparisons: Comparison[];
        } | null;
        product_code: string;
      }
    | undefined,
  id: number,
  code: string,
  price: number,
) {
  const station = data?.station;
  if (station?.station_id !== id) return;
  const comparison =
    station.product_grades?.find((row) => row.product_code === code) ??
    (data?.product_code === code
      ? station.comparisons.find((row) => row.scope === "sigungu")
      : undefined);
  if (comparison?.scope === "sigungu" && comparison.price === price)
    return comparison;
}

type Comparison = {
  product_code?: string;
  scope: string;
  price: number;
  grade: string | null;
  grade_label: string | null;
  difference: number;
};

export function trendPath(
  points: readonly { day: string; instant: number; price: number }[],
  x: (time: number) => number,
  y: (price: number) => number,
) {
  return points
    .map((p, i) => {
      const gap =
        !i || Date.parse(p.day) - Date.parse(points[i - 1].day) > 86400000;
      // A round cap on a short segment keeps isolated observations visible.
      return (
        (gap ? "M" : "L") +
        x(p.instant).toFixed(2) +
        " " +
        y(p.price).toFixed(2) +
        (gap ? "h0.01" : "")
      );
    })
    .join("");
}

export function phoneUri(value: string) {
  const number = value.trim().replace(/[().\s-]/g, "");
  return /^\+?\d{3,15}$/.test(number) ? "tel:" + number : null;
}
