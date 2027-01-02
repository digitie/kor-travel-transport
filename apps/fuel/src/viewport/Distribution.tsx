import { useState } from "react";
import { Text, View } from "react-native";
import { useQuery } from "@tanstack/react-query";
import { FUEL_CHART_ORDER } from "@web/lib/fuel-chart-model";
import { fuelProductLabel } from "@web/lib/transport-presentation";
import {
  distributionTimestamp,
  loadFuelPriceDistribution,
  signedWon,
  won,
  type FuelRegionChip,
  type FuelPriceDistribution,
} from "@web/lib/fuel-price-distribution";
import { get } from "../api";
import { ChartNoAxesCombined, ChevronRight } from "lucide-react-native";
import { Action, Chip, Group, Rows, useColors } from "../ui";
import { PriceChart } from "./PriceChart";

type Props = {
  region: FuelRegionChip;
  initialProduct: string;
  filterQuery?: string;
  onStats: (product: string) => void;
  onClear?: () => void;
};

function unavailable(error: unknown) {
  return (
    error instanceof Object &&
    "status" in error &&
    (error.status === 404 || error.status === 422)
  );
}

export function Distribution({
  region,
  initialProduct,
  filterQuery = "",
  onStats,
  onClear,
}: Props) {
  const c = useColors();
  const [product, setProduct] = useState(initialProduct);
  const [percent, setPercent] = useState(false);
  const [compare, setCompare] = useState(false);
  const { sido_value, sigungu_value, label } = region;
  const { data, isError, error, refetch, isFetching } = useQuery({
    queryKey: [
      "viewport-distribution",
      sido_value,
      sigungu_value,
      product,
      filterQuery,
    ],
    queryFn: ({ signal }) =>
      loadFuelPriceDistribution(
        get,
        {
          kind: "region",
          sido_value,
          sigungu_value,
          label,
        },
        product,
        signal,
        filterQuery,
      ),
    retry: false,
  });
  const failed = isError && !isFetching;
  const local = data?.sigungu;
  const productName = fuelProductLabel(product);
  const note = { color: c.muted, lineHeight: 21 };

  return (
    <View style={{ gap: 14 }}>
      <Text
        accessibilityRole="header"
        style={{ fontWeight: "700", color: c.text, fontSize: 23 }}
      >
        {label}
      </Text>
      <Group
        label="유종"
        value={product}
        options={FUEL_CHART_ORDER.map((code) => ({
          value: code,
          label: fuelProductLabel(code),
        }))}
        onPick={setProduct}
      />
      {failed &&
        (unavailable(error) ? (
          <Text style={note}>이 지역은 가격 분포를 제공하지 않습니다.</Text>
        ) : (
          <>
            <Text accessibilityRole="alert" style={{ color: c.danger }}>
              가격 분포를 불러오지 못했습니다.
            </Text>
            <Action label="다시 시도" onPress={() => void refetch()} />
          </>
        ))}
      {!data ? (
        !failed && (
          <Text accessibilityLiveRegion="polite" style={note}>
            가격 분포 불러오는 중…
          </Text>
        )
      ) : (
        <>
          {data.generated_at && (
            <Text style={note}>{distributionTimestamp(data.generated_at)}</Text>
          )}
          {data.update_pending && <Text style={note}>최신 수집 반영 대기</Text>}
          {!!data.filters_applied.length && (
            <Text style={note}>
              적용한 필터 · {data.filters_applied.join(" · ")}
            </Text>
          )}
          {!data.generated_at ? (
            <Text style={note}>
              아직 공개된 유가 통계가 없습니다. 수집이 끝나면 표시됩니다.
            </Text>
          ) : !local ? (
            <Text style={note}>
              이 시군구에는 이번 통계에 {productName} 가격이 없습니다.
            </Text>
          ) : (
            <>
              <View
                style={{
                  gap: 6,
                  padding: 16,
                  borderRadius: 22,
                  backgroundColor: c.tint,
                }}
              >
                <Text style={{ color: c.text }}>
                  {productName} · 시군구 전체{" "}
                  {local.station_count.toLocaleString("ko-KR")}곳
                </Text>
                <Text
                  style={{ color: c.primary, fontSize: 25, fontWeight: "700" }}
                >
                  평균 {won(local.average_price)}/L
                </Text>
                <Text style={{ color: c.text }}>
                  최저 {won(local.minimum_price)} · 최고{" "}
                  {won(local.maximum_price)}
                </Text>
              </View>
              <ScopeComparison data={data} />
              {local.sufficient ? (
                <>
                  <View
                    style={{
                      flexDirection: "row",
                      flexWrap: "wrap",
                      gap: 8,
                      minHeight: 48,
                    }}
                  >
                    <Chip
                      label="분포(%)"
                      selected={percent}
                      onPress={() => setPercent(!percent)}
                    />
                    <Chip
                      label="전국 대비"
                      selected={compare && !!data.nationwide}
                      disabled={!data.nationwide}
                      onPress={() => setCompare(!compare)}
                    />
                  </View>
                  <PriceChart
                    key={product}
                    local={local}
                    national={compare ? data.nationwide : null}
                    productName={productName}
                    percent={percent}
                  />
                </>
              ) : (
                <Text style={note}>
                  주유소가 {local.station_count}곳이라 분포 그래프를 표시할 수
                  없습니다. 최소 {data.minimum_sample}곳이 필요합니다.
                </Text>
              )}
            </>
          )}
        </>
      )}
      <Rows
        items={[
          {
            key: "stats",
            label: productName + " 지역·기간별 전체 통계",
            icon: ChartNoAxesCombined,
            trailing: ChevronRight,
            onPress: () => onStats(product),
          },
        ]}
      />
      {onClear && <Action outline label="지역 선택 해제" onPress={onClear} />}
    </View>
  );
}

function ScopeComparison({ data }: { data: FuelPriceDistribution }) {
  const c = useColors();
  const local = data.sigungu;
  if (!local || (!data.sido && !data.nationwide)) return null;
  return (
    <View style={{ gap: 10 }}>
      <Text
        accessibilityRole="header"
        style={{ color: c.text, fontWeight: "700", fontSize: 17 }}
      >
        시군구 평균가 비교
      </Text>
      {[data.sido, data.nationwide].map((scope) => {
        if (!scope) return null;
        const delta = local.average_price - scope.average_price;
        return (
          <View
            key={scope.scope}
            style={{ flexDirection: "row", alignItems: "center", gap: 8 }}
          >
            <View style={{ flex: 1 }}>
              <Text style={{ color: c.text }}>
                {scope.label} 평균 {won(scope.average_price)}
              </Text>
              <Text style={{ color: c.muted }}>
                주유소 {scope.station_count.toLocaleString("ko-KR")}곳
              </Text>
            </View>
            <Text
              style={{
                color: delta > 0 ? c.danger : c.primary,
                fontWeight: "700",
              }}
            >
              {signedWon(delta)}
            </Text>
          </View>
        );
      })}
    </View>
  );
}
