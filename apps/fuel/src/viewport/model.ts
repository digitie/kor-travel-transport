export type Prices = {
  product_code: string;
  station_count: number;
  average_price: number;
};

export type RegionPrice = Prices & { region_key: string; label: string };

export function productRows<T extends Prices>(rows: T[], products: string[]) {
  const selected = new Set(products);
  return rows.filter((row) => !selected.size || selected.has(row.product_code));
}

export function rankedRegions(rows: RegionPrice[], product: string) {
  return rows
    .filter((row) => row.product_code === product && row.station_count > 0)
    .sort(
      (a, b) =>
        a.average_price - b.average_price ||
        a.label.localeCompare(b.label, "ko"),
    );
}

export function intervalLabel(
  bin: { start: number; end: number },
  last: boolean,
  maximum: number,
) {
  const amount = (value: number) =>
    Math.round(value).toLocaleString("ko-KR") + "원";
  return (
    amount(bin.start) +
    " ~ " +
    amount(last ? maximum : bin.end) +
    (last ? " 이하" : " 미만")
  );
}
