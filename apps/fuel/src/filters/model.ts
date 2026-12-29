export type AreaChoice = { sido_value: string; sigungu_value: string };

export type Region = AreaChoice & {
  name: string;
  label: string;
  bounds: { west: number; south: number; east: number; north: number };
};

type District = {
  sigungu_value: string;
  sigungu_name: string;
  station_count: number;
  bounds: [number, number, number, number];
};

type Province = {
  sido_value: string;
  sido_name: string;
  sigungu: District[];
};

function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object";
}

function name(value: unknown) {
  return typeof value === "string" && !!value.trim();
}

function district(value: unknown): value is District {
  if (
    !record(value) ||
    !name(value.sigungu_value) ||
    !name(value.sigungu_name) ||
    !Number.isFinite(value.station_count)
  )
    return false;
  const b = value.bounds;
  return (
    Array.isArray(b) &&
    b.length === 4 &&
    b.every(Number.isFinite) &&
    b[0] <= b[2] &&
    b[1] <= b[3]
  );
}

function province(value: unknown): value is Province {
  return (
    record(value) &&
    name(value.sido_value) &&
    name(value.sido_name) &&
    Array.isArray(value.sigungu) &&
    value.sigungu.every(district)
  );
}

export function parseCatalog(value: unknown) {
  if (
    !record(value) ||
    !Array.isArray(value.items) ||
    !value.items.every(province) ||
    !value.items.some((row) => row.sigungu.length)
  ) {
    throw new Error("지역 목록을 불러오지 못했습니다.");
  }
  return { items: value.items };
}

export function toRegion(row: Province, area: District): Region {
  const [west, south, east, north] = area.bounds;
  const label = `${row.sido_name} ${area.sigungu_name}`;
  return {
    sido_value: row.sido_value,
    sigungu_value: area.sigungu_value,
    name: label,
    label,
    bounds: { west, south, east, north },
  };
}

export function toggleProduct(
  order: readonly string[],
  products: string[],
  code: string,
) {
  return order.filter((item) =>
    item === code ? !products.includes(code) : products.includes(item),
  );
}
