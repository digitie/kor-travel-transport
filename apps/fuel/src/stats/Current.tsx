import { useState } from "react";
import { Linking, Text, ToastAndroid, View } from "react-native";
import { MapPin } from "lucide-react-native";
import {
  STALE_STATISTICS_HOURS,
  formatPrice as money,
  isImplausibleMinimum,
  publicMapHref,
  statisticsAgeHours,
  type PublicFuelMetrics as Metrics,
} from "@web/lib/public-fuel-statistics";
import { fuelChartTime } from "@web/lib/fuel-chart-model";
import { Action, Disclosure, useColors } from "../ui";
import { Grid, Note, Status, origin, styles, useCurrent } from "./common";

function Station({
  station,
  product,
}: {
  station: NonNullable<Metrics["cheapest_station"]>;
  product: string;
}) {
  const c = useColors();
  const href = publicMapHref(station, product);
  return (
    <View
      style={{ gap: 5, borderTopWidth: 1, borderColor: c.line, paddingTop: 10 }}
    >
      <Text
        selectable
        style={{ color: c.text, fontWeight: "700", fontSize: 16 }}
      >
        {station.name}
      </Text>
      {!!station.address && (
        <Text selectable style={{ color: c.muted }}>
          {station.address}
        </Text>
      )}
      {href ? (
        <Action
          icon={MapPin}
          label="지도에서 보기"
          onPress={() =>
            void Linking.openURL(origin + href).catch(() =>
              ToastAndroid.show(
                "유가 지도를 열 수 없습니다.",
                ToastAndroid.LONG,
              ),
            )
          }
        />
      ) : (
        <Note>위치 좌표가 없어 지도 링크가 없습니다.</Note>
      )}
    </View>
  );
}

function Ties({
  item,
  scope,
  product,
  count,
}: {
  item: Metrics;
  scope: string;
  product: string;
  count: number;
}) {
  const [open, toggle] = useState(false);
  const inline = !!item.cheapest_stations?.length;
  const query = useCurrent(
    open && !inline
      ? "fuel/statistics?" +
          new URLSearchParams({
            scope,
            product_code: product,
            scope_key: item.scope_key,
            include_history: "false",
          }).toString()
      : null,
  );
  const list = inline
    ? item.cheapest_stations
    : query.data?.items.find((x) => x.scope_key === item.scope_key)
        ?.cheapest_stations;
  const rows =
    list?.filter((s) => s.price === item.minimum_price).slice(0, 10) ?? [];
  return (
    <>
      <Disclosure
        label={"같은 최저가 " + count + "곳"}
        open={open}
        onPress={() => toggle(!open)}
      />
      {open && (
        <>
          {!inline && <Status query={query} what="최저가 목록" />}
          {rows.map((s) => (
            <Station key={s.station_key} station={s} product={product} />
          ))}
          {(inline || query.data) && count > rows.length && (
            <Note>
              가격순 목록은 최대 10곳입니다. 같은 가격 {count}곳 중{" "}
              {rows.length}곳을 표시합니다.
            </Note>
          )}
        </>
      )}
    </>
  );
}

export function Current({
  item,
  scope,
  product,
  pending,
  generated,
}: {
  item: Metrics;
  scope: string;
  product: string;
  pending: boolean;
  generated: string;
}) {
  const c = useColors();
  const highway = scope.startsWith("highway");
  const count = item.cheapest_station_count ?? 1;
  const time = item.generated_at || generated;
  const age = statisticsAgeHours(time);
  const code = item.product_code ?? product;
  return (
    <>
      <Grid
        rows={[
          ["평균 가격", money(item.average_price), "원/L"],
          [highway ? "휴게소" : "주유소", money(item.station_count), "곳"],
          ["최저 가격", money(item.minimum_price), "원/L"],
          ["최고 가격", money(item.maximum_price), "원/L"],
        ]}
      />
      <Note>{fuelChartTime(time)} 기준 (KST)</Note>
      {pending && <Note>새로 수집한 가격을 통계에 반영하고 있습니다.</Note>}
      {age != null && age >= STALE_STATISTICS_HOURS && (
        <Note warning>
          갱신 지연 · {Math.floor(age)}시간 전 통계로 현재 가격과 다를 수
          있습니다.
        </Note>
      )}
      <Text style={[styles.title, { color: c.text }]}>
        최저가 {highway ? "휴게소" : "주유소"} · {money(item.minimum_price)}원/L
      </Text>
      {isImplausibleMinimum(item.minimum_price, item.average_price) && (
        <Note warning>
          평균보다 30% 넘게 낮아 입력 오류일 수 있습니다. 실제 판매가를
          확인하세요.
        </Note>
      )}
      {item.cheapest_station ? (
        <Station station={item.cheapest_station} product={code} />
      ) : (
        <Note>최저가 판매처 정보가 없습니다.</Note>
      )}
      {count > 1 && (
        <Ties
          key={scope + code + item.scope_key}
          item={item}
          scope={scope}
          product={code}
          count={count}
        />
      )}
    </>
  );
}
