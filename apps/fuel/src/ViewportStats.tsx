import { publicFuelPricesStale } from "@web/lib/public-fuel-freshness";
import { useState } from "react";
import { Text, View } from "react-native";
import { FUEL_CHART_ORDER, fuelChartTime } from "@web/lib/fuel-chart-model";
import { fuelProductLabel } from "@web/lib/transport-presentation";
import {
  displayedRegion,
  signedWon,
  won,
  type FuelCenterSigungu,
  type FuelViewportSigungu,
} from "@web/lib/fuel-price-distribution";
import { ChartNoAxesCombined, ChevronRight } from "lucide-react-native";
import { Sheet, Action, Group, Rows, useColors } from "./ui";
import {
  productRows,
  rankedRegions,
  type Prices,
  type RegionPrice,
} from "./viewport/model";
import { Distribution } from "./viewport/Distribution";

export type ViewportData = {
  fuel_statistics?: (Prices & {
    minimum_price: number;
    maximum_price?: number;
    update_pending?: boolean;
    generated_at?: string;
  })[];
  fuel_regions?: RegionPrice[];
  fuel_viewport_sigungu?: FuelViewportSigungu[];
  fuel_center_sigungu?: FuelCenterSigungu | null;
  fuel_prices_stale?: boolean;
  fuel_prices_last_refreshed_at?: string | null;
};

export type ViewportStatsProps = {
  data: ViewportData | undefined | null;
  products: string[];
  onClose: () => void;
  onStats: (product: string) => void;
  filterQuery?: string;
  selectedRegion?: {
    sido_value: string;
    sigungu_value: string;
    label: string;
  } | null;
  onClearRegion?: () => void;
  pending?: boolean;
  failed?: boolean;
  onRetry?: () => void;
};

export function ViewportStats({
  data,
  products,
  onClose,
  onStats,
  filterQuery,
  selectedRegion,
  onClearRegion,
  pending,
  failed,
  onRetry,
}: ViewportStatsProps) {
  const c = useColors();
  const [open, setOpen] = useState(false);
  const [choice, setChoice] = useState<string>();
  const rows = productRows(data?.fuel_statistics ?? [], products);
  const areas = productRows(data?.fuel_regions ?? [], products);
  const codes = FUEL_CHART_ORDER.filter((code) =>
    areas.some((row) => row.product_code === code),
  );
  const initial =
    FUEL_CHART_ORDER.find((code) => products.includes(code)) ?? "B027";
  const product =
    choice && codes.includes(choice) ? choice : (codes[0] ?? initial);
  const ranked = rankedRegions(areas, product);
  const average = rows.find(
    (row) => row.product_code === product,
  )?.average_price;
  const region = displayedRegion(
    selectedRegion ?? undefined,
    data?.fuel_viewport_sigungu ?? [],
    data?.fuel_center_sigungu,
  );
  const clear =
    region?.selected && onClearRegion
      ? () => {
          setOpen(false);
          onClearRegion();
        }
      : undefined;
  const refreshed = data?.fuel_prices_last_refreshed_at;
  const heading = { color: c.text, fontSize: 19, fontWeight: "700" as const };

  return (
    <>
      <Sheet title="현재 지도 범위 통계" onClose={onClose}>
        <View style={{ gap: 14 }}>
          {failed && (
            <>
              <Text accessibilityRole="alert" style={{ color: c.danger }}>
                지도 범위 통계를 불러오지 못했습니다.
              </Text>
              {onRetry && <Action label="다시 조회" onPress={onRetry} />}
            </>
          )}
          {!data ? (
            pending && <Text style={{ color: c.muted }}>통계 조회 중…</Text>
          ) : (
            <>
              {(refreshed || data.fuel_prices_stale != null) && (
                <Text
                  style={{
                    color: publicFuelPricesStale(data) ? c.danger : c.muted,
                  }}
                >
                  {publicFuelPricesStale(data) ? "가격 갱신 지연" : "가격 갱신"}
                  {refreshed ? " · " + fuelChartTime(refreshed) : ""}
                </Text>
              )}
              {region && (
                <View
                  style={{
                    backgroundColor: c.tint,
                    borderRadius: 24,
                    padding: 16,
                    gap: 8,
                  }}
                >
                  <Text style={{ color: c.muted }}>
                    {
                      {
                        selected: "선택한 지역",
                        center: "지도 중심에서 가장 가까운 주유소 기준",
                        viewport: "지도 안 주유소가 가장 많은 지역",
                      }[region.basis]
                    }
                  </Text>
                  <Text accessibilityRole="header" style={heading}>
                    {region.label}
                  </Text>
                  {region.station_count != null && (
                    <Text style={{ color: c.text }}>
                      지도 안 주유소{" "}
                      {region.station_count.toLocaleString("ko-KR")}곳
                    </Text>
                  )}
                  <Action
                    primary
                    label={
                      fuelProductLabel(initial) + " 가격 분포와 지역 평균 비교"
                    }
                    onPress={() => setOpen(true)}
                  />
                  {clear && (
                    <Action outline label="지역 선택 해제" onPress={clear} />
                  )}
                </View>
              )}
              {!rows.length && (
                <Text style={{ color: c.muted }}>
                  선택한 범위의 유가 통계가 없습니다.
                </Text>
              )}
              {rows.map((row) => (
                <View
                  key={row.product_code}
                  style={{
                    backgroundColor: c.soft,
                    borderRadius: 20,
                    padding: 16,
                    gap: 10,
                  }}
                >
                  <Text accessibilityRole="header" style={heading}>
                    {fuelProductLabel(row.product_code)}{" "}
                    <Text style={{ fontSize: 14, color: c.muted }}>
                      주유소 {row.station_count.toLocaleString("ko-KR")}곳
                    </Text>
                  </Text>
                  <View
                    style={{ flexDirection: "row", flexWrap: "wrap", gap: 10 }}
                  >
                    {(
                      [
                        ["평균", row.average_price],
                        ["최저", row.minimum_price],
                        ["최고", row.maximum_price],
                      ] as const
                    ).map(
                      ([label, value]) =>
                        value != null && (
                          <View key={label} style={{ flexGrow: 1 }}>
                            <Text style={{ color: c.muted }}>{label}</Text>
                            <Text
                              style={{
                                color: label === "최저" ? c.primary : c.text,
                                fontSize: 18,
                                fontWeight: "700",
                              }}
                            >
                              {won(value)}
                              <Text style={{ fontSize: 12 }}>/L</Text>
                            </Text>
                          </View>
                        ),
                    )}
                  </View>
                  {row.generated_at && (
                    <Text style={{ color: c.muted }}>
                      {fuelChartTime(row.generated_at)} 수집 기준
                    </Text>
                  )}
                </View>
              ))}
              {rows.some((row) => row.update_pending) && (
                <Text style={{ color: c.muted }}>최신 수집 통계 반영 대기</Text>
              )}
              {!!codes.length && (
                <>
                  <Text accessibilityRole="header" style={heading}>
                    지역별 평균가
                  </Text>
                  <Group
                    label="유종"
                    value={product}
                    options={codes.map((code) => ({
                      value: code,
                      label: fuelProductLabel(code),
                    }))}
                    onPick={setChoice}
                  />
                  {average != null && (
                    <Text style={{ color: c.muted }}>
                      지도 범위 평균 {won(average)}/L 대비 · 낮은 가격순
                    </Text>
                  )}
                  {ranked.map((row) => (
                    <View
                      key={row.region_key}
                      style={{
                        flexDirection: "row",
                        alignItems: "center",
                        gap: 10,
                        paddingBottom: 10,
                        borderBottomColor: c.line,
                        borderBottomWidth: 1,
                      }}
                    >
                      <View style={{ flex: 1 }}>
                        <Text style={{ color: c.text, fontWeight: "600" }}>
                          {row.label}
                        </Text>
                        <Text style={{ color: c.muted }}>
                          {row.station_count.toLocaleString("ko-KR")}곳
                        </Text>
                      </View>
                      <View style={{ alignItems: "flex-end" }}>
                        <Text style={{ color: c.text, fontWeight: "700" }}>
                          {won(row.average_price)}/L
                        </Text>
                        {average != null && (
                          <Text
                            style={{
                              color:
                                row.average_price < average
                                  ? c.primary
                                  : c.muted,
                            }}
                          >
                            {signedWon(row.average_price - average)}
                          </Text>
                        )}
                      </View>
                    </View>
                  ))}
                </>
              )}
            </>
          )}
          <Rows
            items={[
              {
                key: "stats",
                label: fuelProductLabel(product) + " 지역·기간별 전체 통계",
                icon: ChartNoAxesCombined,
                trailing: ChevronRight,
                onPress: () => onStats(product),
              },
            ]}
          />
        </View>
      </Sheet>
      {open && region && (
        <Sheet title="시군구 가격 분포" onClose={() => setOpen(false)}>
          <Distribution
            region={region}
            initialProduct={initial}
            filterQuery={filterQuery}
            onStats={onStats}
            onClear={clear}
          />
        </Sheet>
      )}
    </>
  );
}
