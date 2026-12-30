import { useMemo, useState } from "react";
import { Pressable, Text, View } from "react-native";
import Svg, { Circle, G, Line, Path, Text as Label } from "react-native-svg";
import {
  formatPrice as money,
  type PublicFuelTrendPoint as Point,
  type PublicFuelTrendBucket as Bucket,
} from "@web/lib/public-fuel-statistics";
import { fuelChartTime } from "@web/lib/fuel-chart-model";
import { Action, useColors } from "../ui";
import { difference, nearest, plot } from "./plot";
import { Note, signed, styles } from "./common";

const height = 180;
const left = 52;
export const price = (n: number | null) => (n == null ? "미제공" : money(n));
export const span = (p: Point) =>
  p.first_day === p.last_day ? p.first_day : p.first_day + " ~ " + p.last_day;

export function Chart({
  points,
  bucket,
  range,
  comparison,
}: {
  points: Point[];
  bucket: Bucket;
  range: boolean;
  comparison: Point[];
}) {
  const c = useColors();
  const [width, resize] = useState(280);
  const [day, select] = useState("");
  const inner = Math.max(10, width - left - 10);
  const graph = useMemo(() => {
    const samples = (
      rows: Point[],
      key: "average_price" | "minimum_price" | "maximum_price",
    ) => rows.map((row) => ({ day: row.day, value: row[key] }));
    return plot(
      [
        samples(points, "average_price"),
        samples(comparison, "average_price"),
        range ? samples(points, "minimum_price") : [],
        range ? samples(points, "maximum_price") : [],
      ],
      inner,
      height,
      { day: 1, week: 7, month: 31 }[bucket],
    );
  }, [points, comparison, range, inner, bucket]);
  if (!graph) return <Note>표시할 기록이 없습니다.</Note>;
  const { min, max, start, end, lines } = graph;
  const dots = lines[0]!.flat();
  const pos = dots.findIndex((d) => points[d.index]?.day === day);
  const index = pos < 0 ? dots.length - 1 : pos;
  const focus = dots[index];
  if (!focus) return <Note>표시할 기록이 없습니다.</Note>;
  const point = points[focus.index]!;
  const other = comparison.find((p) => p.day === point.day);
  const move = (i: number) => {
    const dot = dots[i];
    if (dot) select(points[dot.index]!.day);
  };
  const bars = range && points.length <= 40;
  const highs = new Map(lines[3]!.flat().map((d) => [d.index, d]));
  const axis = (t: number) =>
    new Date(t).toISOString().slice(2, 10).replace(/-/g, ".");
  return (
    <>
      <Note>
        평균 실선
        {range
          ? bars
            ? " · 세로선 양 끝은 최저·최고"
            : " · 점선은 최저·최고"
          : ""}
        {comparison.length ? " · 긴 파선은 전국 평균" : ""} (원/L)
      </Note>
      <Pressable
        accessibilityRole="adjustable"
        accessibilityLabel="가격 추이"
        accessibilityValue={{
          text: span(point) + " 평균 " + money(point.average_price) + "원",
        }}
        accessibilityActions={[{ name: "increment" }, { name: "decrement" }]}
        onAccessibilityAction={(e) =>
          move(index + (e.nativeEvent.actionName === "increment" ? 1 : -1))
        }
        onLayout={(e) => resize(e.nativeEvent.layout.width)}
        onPress={(e) => {
          const i = nearest(dots, e.nativeEvent.locationX - left);
          if (i != null) select(points[i]!.day);
        }}
      >
        <View pointerEvents="none">
          <Svg width={width} height={height + 46}>
            {[0, 1, 2, 3, 4].map((i) => {
              const y = 12 + (i * height) / 4;
              return (
                <Line
                  key={i}
                  x1={left}
                  x2={left + inner}
                  y1={y}
                  y2={y}
                  stroke={c.line}
                />
              );
            })}
            {[0, 1, 2, 3, 4].map((i) => (
              <Label
                key={i}
                x={left - 6}
                y={16 + (i * height) / 4}
                fontSize={12}
                fill={c.muted}
                textAnchor="end"
              >
                {money(max - (i * (max - min)) / 4)}
              </Label>
            ))}
            {(start === end ? [0.5] : inner > 205 ? [0, 0.5, 1] : [0, 1]).map(
              (f) => (
                <Label
                  key={f}
                  x={left + f * inner}
                  y={height + 34}
                  fill={c.muted}
                  fontSize={12}
                  textAnchor={f === 0 ? "start" : f === 1 ? "end" : "middle"}
                >
                  {axis(start + (end - start) * f)}
                </Label>
              ),
            )}
            {bars &&
              lines[2]!.flat().map((d) => {
                const high = highs.get(d.index);
                return high && high.y <= d.y ? (
                  <Line
                    key={d.index}
                    x1={left + d.x}
                    x2={left + d.x}
                    y1={12 + d.y}
                    y2={12 + high.y}
                    stroke={c.primary}
                    strokeOpacity={0.65}
                    strokeWidth={2}
                  />
                ) : null;
              })}
            {(bars ? [1, 0] : [2, 3, 1, 0]).map((k) => {
              const color = k === 1 ? c.muted : c.primary;
              const runs = lines[k]!;
              if (!runs.length) return null;
              return (
                <G key={k} transform={`translate(${left - 5} 7)`}>
                  <Path
                    d={runs
                      .map(
                        (run) =>
                          "M" +
                          run.map((d) => 5 + d.x + "," + (5 + d.y)).join(" L"),
                      )
                      .join(" ")}
                    fill="none"
                    stroke={color}
                    strokeLinejoin="round"
                    strokeWidth={k === 0 ? 2.6 : 1.6}
                    strokeDasharray={
                      k === 0 ? undefined : k === 1 ? "8 4" : "2 3"
                    }
                  />
                  {runs
                    .filter((run) => run.length === 1)
                    .map(
                      ([d]) =>
                        d && (
                          <Circle
                            key={d.index}
                            cx={5 + d.x}
                            cy={5 + d.y}
                            r={2.5}
                            fill={color}
                          />
                        ),
                    )}
                </G>
              );
            })}
            <Line
              x1={left + focus.x}
              x2={left + focus.x}
              y1={12}
              y2={12 + height}
              stroke={c.muted}
              strokeDasharray="3 4"
            />
            <Circle
              cx={left + focus.x}
              cy={12 + focus.y}
              r={5}
              stroke={c.surface}
              strokeWidth={2}
              fill={c.primary}
            />
          </Svg>
        </View>
      </Pressable>
      <View style={[styles.card, { backgroundColor: c.soft, gap: 5 }]}>
        <Note>
          {span(point)} · 기록 {point.day_count}일
        </Note>
        <Text style={[styles.title, { color: c.primary }]}>
          평균 {money(point.average_price)}원/L
        </Text>
        <Note>
          최저 {price(point.minimum_price)} · 최고 {price(point.maximum_price)}{" "}
          · {money(point.station_count)}곳
        </Note>
        {comparison.length > 0 && (
          <Note>
            {other
              ? "전국 " +
                money(other.average_price) +
                "원 대비 " +
                signed(difference(point.average_price, other.average_price)) +
                "원"
              : "해당 기간 전국 기록 없음"}
          </Note>
        )}
        <Note>{fuelChartTime(point.generated_at)} 수집 (KST)</Note>
        <View style={[styles.row, { justifyContent: "space-between" }]}>
          <Action
            outline
            label="이전"
            onPress={() => move(index - 1)}
            disabled={!index}
          />
          <Note>
            {index + 1} / {dots.length}
          </Note>
          <Action
            outline
            label="다음"
            onPress={() => move(index + 1)}
            disabled={index === dots.length - 1}
          />
        </View>
      </View>
    </>
  );
}
