import { useState } from "react";
import { Pressable, Text, View } from "react-native";
import Svg, { Line, Polyline, Rect, Text as SvgText } from "react-native-svg";
import {
  distributionSummary,
  histogramValues,
  priceAxisRange,
  won,
  type FuelPriceScope,
  type FuelSigunguDistribution,
} from "@web/lib/fuel-price-distribution";
import { Disclosure, useColors } from "../ui";
import { intervalLabel } from "./model";

type Props = {
  local: FuelSigunguDistribution;
  national: FuelPriceScope | null;
  productName: string;
  percent: boolean;
};

export function PriceChart({ local, national, productName, percent }: Props) {
  const c = useColors();
  const [showTable, setShowTable] = useState(false);
  const [selected, setSelected] = useState<number>();
  const [width, setWidth] = useState(300);
  const plot = Math.max(1, width - 64);
  const { min, max, interval } = priceAxisRange(local, national, !!national);
  const y = (price: number) => 154 - (142 * (price - min)) / (max - min);
  const ticks = Array.from(
    { length: Math.round((max - min) / interval) + 1 },
    (_, i) => min + i * interval,
  );
  const values = histogramValues(local, percent);
  const peak = Math.max(0, ...values);
  const index =
    selected != null && selected < values.length
      ? selected
      : values.indexOf(peak);
  const bin = local.histogram[index];
  const step = width / Math.max(1, values.length);
  const unit = percent ? "%" : "개";
  const heading = { color: c.text, fontWeight: "700" as const, fontSize: 16 };
  const summary = distributionSummary(local, productName, percent);

  return (
    <View
      style={{ gap: 10 }}
      onLayout={(event) =>
        setWidth(Math.max(1, event.nativeEvent.layout.width))
      }
    >
      <Text style={heading}>{productName} 가격 · 낮은 순</Text>
      <Svg width={width} height={182} accessible={false}>
        {ticks.map((price) => (
          <Line
            key={price}
            x1={48}
            x2={48 + plot}
            y1={y(price)}
            y2={y(price)}
            stroke={c.line}
          />
        ))}
        {ticks.map((price) => (
          <SvgText
            key={price}
            x={43}
            y={y(price) + 4}
            textAnchor="end"
            fontSize={12}
            fill={c.muted}
          >
            {price.toLocaleString("ko-KR")}
          </SvgText>
        ))}
        {national &&
          [
            national.minimum_price,
            national.average_price,
            national.maximum_price,
          ].map((price, i) => (
            <Line
              key={i}
              x1={48}
              x2={48 + plot}
              y1={y(price)}
              y2={y(price)}
              stroke={i === 1 ? c.series[1] : c.muted}
              strokeDasharray="5 4"
              strokeWidth={1.5}
            />
          ))}
        <Polyline
          fill="none"
          stroke={c.primary}
          strokeWidth={3}
          strokeLinejoin="round"
          points={local.quantiles
            .map(
              (point) =>
                48 + (point.percent * plot) / 100 + "," + y(point.price),
            )
            .join(" ")}
        />
        {[0, 25, 50, 75, 100].map((value) => (
          <SvgText
            key={value}
            x={48 + (value * plot) / 100}
            y={174}
            fontSize={12}
            textAnchor="middle"
            fill={c.muted}
          >
            {value + "%"}
          </SvgText>
        ))}
      </Svg>
      {national && (
        <View style={{ gap: 4 }}>
          <Text style={{ color: c.text }}>
            전국 평균 {won(national.average_price)} · 주황 점선
          </Text>
          <Text style={{ color: c.muted }}>
            전국 최저 {won(national.minimum_price)} · 최고{" "}
            {won(national.maximum_price)} · 회색 점선
          </Text>
        </View>
      )}
      {!!values.length && (
        <>
          <Text style={heading}>
            가격 구간별 주유소 {percent ? "비율" : "수"} · 최대 {peak}
            {unit}
          </Text>
          <Pressable
            accessibilityRole="adjustable"
            accessibilityLabel="가격 구간별 주유소"
            accessibilityValue={{
              text:
                intervalLabel(
                  bin,
                  index === values.length - 1,
                  local.maximum_price,
                ) +
                " · " +
                values[index] +
                unit,
            }}
            accessibilityActions={[
              { name: "increment" },
              { name: "decrement" },
            ]}
            onAccessibilityAction={({ nativeEvent }) =>
              setSelected(
                Math.max(
                  0,
                  Math.min(
                    values.length - 1,
                    index + (nativeEvent.actionName === "increment" ? 1 : -1),
                  ),
                ),
              )
            }
            onPress={({ nativeEvent }) =>
              setSelected(
                Math.max(
                  0,
                  Math.min(
                    values.length - 1,
                    Math.floor(nativeEvent.locationX / step),
                  ),
                ),
              )
            }
          >
            <Svg
              width={width}
              height={108}
              accessible={false}
              pointerEvents="none"
            >
              {values.map((value, i) => {
                const height = (106 * value) / (peak || 1);
                return (
                  <Rect
                    key={i}
                    x={i * step + step * 0.06}
                    y={108 - height}
                    width={step * 0.88}
                    height={height}
                    rx={Math.min(4, step / 4)}
                    opacity={i === index ? 1 : 0.65}
                    fill={c.primary}
                  />
                );
              })}
            </Svg>
          </Pressable>
          <View
            style={{ flexDirection: "row", justifyContent: "space-between" }}
          >
            <Text style={{ color: c.muted }}>
              {won(local.histogram[0].start)}
            </Text>
            <Text style={{ color: c.muted }}>{won(local.maximum_price)}</Text>
          </View>
          <Text style={{ color: c.primary, fontWeight: "700" }}>
            {intervalLabel(
              bin,
              index === values.length - 1,
              local.maximum_price,
            )}{" "}
            · {values[index]}
            {unit}
          </Text>
          <Text style={{ color: c.muted, lineHeight: 21 }}>{summary}</Text>
          <Disclosure
            label="가격 구간 표"
            open={showTable}
            onPress={() => setShowTable(!showTable)}
          />
          {showTable &&
            local.histogram.map((bin, i) => (
              <View
                key={bin.start}
                style={{
                  flexDirection: "row",
                  gap: 10,
                  borderBottomWidth: 1,
                  borderBottomColor: c.line,
                  paddingVertical: 6,
                }}
              >
                <Text style={{ color: c.text, flex: 1 }}>
                  {intervalLabel(
                    bin,
                    i === values.length - 1,
                    local.maximum_price,
                  )}
                </Text>
                <Text style={{ color: c.primary, fontWeight: "700" }}>
                  {values[i]}
                  {unit}
                </Text>
              </View>
            ))}
        </>
      )}
    </View>
  );
}
