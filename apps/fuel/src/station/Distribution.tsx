import { useState } from "react";
import { Text, View } from "react-native";
import Svg, {
  Circle,
  Line,
  Polyline,
  Rect,
  Text as Label,
} from "react-native-svg";
import {
  distributionSummary,
  distributionTimestamp,
  histogramValues,
  pinnedPercent,
  priceAxisRange,
  signedWon,
  won,
  type FuelPriceDistribution,
  type FuelSigunguDistribution,
} from "@web/lib/fuel-price-distribution";
import { fuelProductLabel } from "@web/lib/transport-presentation";
import { Chip, Disclosure, useColors } from "../ui";
import { styles as s } from "./common";

export function Distribution({ data }: { data: FuelPriceDistribution }) {
  const c = useColors();
  const [expanded, setExpanded] = useState(false);
  const local = data.sigungu,
    station = data.station;
  const note = [s.note, { color: c.muted }];
  if (!data.generated_at)
    return <Text style={note}>아직 공개된 통계가 없습니다.</Text>;
  return (
    <>
      <Text style={note}>
        {distributionTimestamp(data.generated_at)}
        {data.update_pending ? " · 최신 수집 반영 대기" : ""}
      </Text>
      {!!data.filters_applied.length && (
        <Text style={note}>적용 필터 · {data.filters_applied.join(" · ")}</Text>
      )}
      {station?.price != null && station.sells_product ? (
        <Text style={[s.strong, { color: c.text }]}>
          이 주유소 · 통계 기준 {won(station.price)}/L
        </Text>
      ) : (
        <Text style={note}>이번 통계에 이 주유소의 가격이 없습니다.</Text>
      )}
      {station?.comparisons.map((row) => (
        <View
          key={row.scope}
          style={{
            borderTopWidth: 1,
            borderColor: c.line,
            paddingTop: 10,
            gap: 4,
          }}
        >
          <View style={[s.row, { justifyContent: "space-between" }]}>
            <Text style={[s.strong, { color: c.text }]}>
              {row.label} · {row.station_count}곳
            </Text>
            <Text style={[s.strong, { color: c.primary }]}>
              {row.grade && row.sufficient
                ? [row.grade, row.grade_label].join(" ")
                : "비교 부족"}
            </Text>
          </View>
          <Text style={note}>
            평균 {won(row.average_price)} · {signedWon(row.difference)}
            {row.sufficient ? " · 낮은 순 " + row.percentile + "%" : ""}
          </Text>
        </View>
      ))}
      {!local ? (
        <Text style={note}>이 시군구에 해당 유종 가격이 없습니다.</Text>
      ) : !local.sufficient ? (
        <Text style={note}>
          {local.label} {local.station_count}곳 · 최소 {data.minimum_sample}
          곳부터 분포를 표시합니다.{"\n"}
          최저 {won(local.minimum_price)} · 평균 {won(local.average_price)} ·
          최고 {won(local.maximum_price)}
        </Text>
      ) : (
        <>
          <Disclosure
            label="지역 가격 분포"
            open={expanded}
            onPress={() => setExpanded(!expanded)}
          />
          {expanded && <Chart local={local} data={data} />}
        </>
      )}
    </>
  );
}

function Chart({
  local,
  data,
}: {
  local: FuelSigunguDistribution;
  data: FuelPriceDistribution;
}) {
  const c = useColors();
  const [percent, setPercent] = useState(false);
  const [compare, setCompare] = useState(false);
  const [table, setTable] = useState(false);
  const [width, setWidth] = useState(280);
  const price = data.station?.price;
  const national = compare ? data.nationwide : null;
  const { min, max, interval } = priceAxisRange(
    local,
    national,
    !!national,
    price,
  );
  const x = (n: number) => 54 + ((width - 64) * n) / 100;
  const y = (p: number) => 145 - (130 * (p - min)) / (max - min);
  const values = histogramValues(local, percent);
  const peak = Math.max(0.1, ...values);
  const step = width / Math.max(1, values.length);
  const note = [s.note, { color: c.muted }];
  const nationalLines = national
    ? [national.minimum_price, national.average_price, national.maximum_price]
    : [];
  return (
    <View
      style={{ gap: 10 }}
      onLayout={(e) => setWidth(Math.max(70, e.nativeEvent.layout.width))}
    >
      <View style={s.row}>
        <Chip
          label="분포 (%)"
          selected={percent}
          onPress={() => setPercent(!percent)}
        />
        <Chip
          label="전국 대비"
          selected={!!national}
          disabled={!data.nationwide}
          onPress={() => setCompare(!compare)}
        />
      </View>
      <Text style={[s.strong, { color: c.text }]}>
        {local.label} · 낮은 가격부터
      </Text>
      <Svg width="100%" height={170}>
        {Array.from(
          { length: 1 + Math.round((max - min) / interval) },
          (_, i) => min + interval * i,
        ).map((p) => (
          <Line
            key={p}
            x1={x(0)}
            x2={x(100)}
            y1={y(p)}
            y2={y(p)}
            stroke={c.line}
          />
        ))}
        {Array.from(
          { length: 1 + Math.round((max - min) / interval) },
          (_, i) => min + interval * i,
        ).map((p) => (
          <Label key={p} x={0} y={y(p) + 4} fill={c.muted} fontSize={12}>
            {won(p)}
          </Label>
        ))}
        {nationalLines.map((p, i) => (
          <Line
            key={i}
            x1={x(0)}
            x2={x(100)}
            y1={y(p)}
            y2={y(p)}
            stroke={c.muted}
            strokeDasharray="5 4"
          />
        ))}
        {!!local.quantiles.length && (
          <Polyline
            points={local.quantiles
              .map((q) => x(q.percent) + "," + y(q.price))
              .join(" ")}
            stroke={c.primary}
            strokeWidth={3}
            fill="none"
          />
        )}
        {price != null && !!local.quantiles.length && (
          <Circle
            cx={x(pinnedPercent(local, price))}
            cy={y(price)}
            r={6}
            fill={c.series[1]}
            stroke={c.surface}
            strokeWidth={2}
          />
        )}
        {[0, 50, 100].map((p) => (
          <Label
            key={p}
            x={x(p)}
            y={165}
            textAnchor={p === 100 ? "end" : "middle"}
            fill={c.muted}
            fontSize={12}
          >
            {p + "%"}
          </Label>
        ))}
      </Svg>
      {price != null && (
        <Text style={[s.strong, { color: c.text }]}>
          <Text style={{ color: c.series[1] }}>●</Text> 이 주유소 {won(price)}/L
        </Text>
      )}
      {national && (
        <Text style={note}>
          점선 · 전국 최저 {won(national.minimum_price)} / 평균{" "}
          {won(national.average_price)} / 최고 {won(national.maximum_price)}
        </Text>
      )}
      <Text style={[s.strong, { color: c.text }]}>
        가격 구간별 {percent ? "비율" : "주유소 수"} · 최대 {peak}
        {percent ? "%" : "곳"}
      </Text>
      <Svg width="100%" height={94}>
        {values.map((v, i) => {
          const h = (90 * v) / peak,
            bin = local.histogram[i];
          const here = price != null && price >= bin.start && price < bin.end;
          return (
            <Rect
              key={i}
              x={step * i}
              y={92 - h}
              height={h}
              width={step * 0.88}
              rx={Math.min(3, step / 4)}
              fill={here ? c.series[1] : c.primary}
            />
          );
        })}
      </Svg>
      {!!values.length && (
        <View style={[s.row, { justifyContent: "space-between" }]}>
          <Text style={note}>{won(local.histogram[0].start)} 이상</Text>
          <Text style={note}>
            {won(local.histogram[values.length - 1].end)} 미만
          </Text>
        </View>
      )}
      <Text style={note}>
        {distributionSummary(
          local,
          fuelProductLabel(data.product_code),
          percent,
        )}
      </Text>
      <Disclosure
        label="구간별 표"
        open={table}
        onPress={() => setTable(!table)}
      />
      {table &&
        local.histogram.map((bin, i) => (
          <View key={i} style={[s.row, { justifyContent: "space-between" }]}>
            <Text style={note}>
              {won(bin.start)} 이상 ~ {won(bin.end)} 미만
            </Text>
            <Text style={[s.strong, { color: c.text }]}>
              {values[i]}
              {percent ? "%" : "곳"}
            </Text>
          </View>
        ))}
      {!!data.grade_rule.length && (
        <Text style={note}>
          낮은 가격부터 적용하는 등급 기준{"\n"}
          {data.grade_rule
            .map(
              (rule) =>
                rule.grade +
                " " +
                rule.label +
                " · " +
                (rule.percentile_below == null
                  ? "나머지"
                  : rule.percentile_below + "% 미만"),
            )
            .join("\n")}
        </Text>
      )}
    </View>
  );
}
