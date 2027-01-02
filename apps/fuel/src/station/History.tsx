import { get } from "../api";
import { useMemo, useState } from "react";
import { ActivityIndicator, Pressable, Text, View } from "react-native";
import Svg, { Circle, Line, Path } from "react-native-svg";
import { useQuery } from "@tanstack/react-query";
import {
  loadFuelStationHistory,
  fuelHistorySeries,
  type FuelStationHistory,
} from "@web/lib/fuel-station-history";
import { fuelChartTime, FUEL_CHART_ORDER } from "@web/lib/fuel-chart-model";
import { fuelProductLabel } from "@web/lib/transport-presentation";
import { Action, Disclosure, Group, useColors } from "../ui";
import { amount, Retry, styles as s } from "./common";
import { trendPath } from "./model";

export function History({ id }: { id: number }) {
  const c = useColors();
  const query = useQuery({
    queryKey: ["station", id, "history"],
    retry: false,
    queryFn: ({ signal }) =>
      loadFuelStationHistory(id, "opinet_browser", signal, get),
  });
  return (
    <View style={{ gap: 12 }}>
      <Text accessibilityRole="header" style={[s.heading, { color: c.text }]}>
        최근 30일 유가
      </Text>
      {query.isPending && (
        <ActivityIndicator
          accessibilityLabel="가격 이력 조회 중"
          color={c.primary}
        />
      )}
      {query.error && (
        <Retry
          key={query.errorUpdatedAt}
          label="가격 이력"
          error={query.error}
          retry={() => void query.refetch()}
        />
      )}
      {query.data && <Observations data={query.data} />}
    </View>
  );
}

function Observations({ data }: { data: FuelStationHistory }) {
  const c = useColors();
  const [picked, setFilter] = useState("");
  const [opened, setPage] = useState(-1);
  const [width, setWidth] = useState(300);
  const [cursor, setCursor] = useState<number>();
  const series = useMemo(() => fuelHistorySeries(data), [data]);
  // 다시 읽은 자료가 줄었으면 없는 유종과 쪽을 가리키지 않는다.
  const filter = series.some((row) => row.product === picked) ? picked : "";
  const visible = useMemo(
    () => series.filter((row) => !filter || filter === row.product),
    [series, filter],
  );
  const points = useMemo(
    () =>
      visible
        .flatMap((row) => row.points)
        .sort((a, b) => b.instant - a.instant),
    [visible],
  );
  const from = Date.parse(data.window.from_at),
    to = Date.parse(data.window.to_at);
  if (!points.length)
    return (
      <Text style={{ color: c.muted }}>
        최근 30일에 저장된 가격 관측이 없습니다.
      </Text>
    );
  const min = points.reduce((n, p) => Math.min(n, p.price), Infinity);
  const max = points.reduce((n, p) => Math.max(n, p.price), 0);
  const x = (t: number) => 6 + ((width - 12) * (t - from)) / (to - from);
  const y = (price: number) =>
    max === min ? 80 : 150 - (140 * (price - min)) / (max - min);
  const color = (code: string) =>
    c.series[FUEL_CHART_ORDER.indexOf(code)] ?? c.muted;
  const selected =
    cursor === undefined
      ? undefined
      : points.reduce((a, b) =>
          Math.abs(a.instant - cursor) <= Math.abs(b.instant - cursor) ? a : b,
        );
  const size = 25;
  const page = Math.min(opened, Math.ceil(points.length / size) - 1);
  return (
    <>
      <Group
        label="그래프에 표시할 유종"
        value={filter}
        options={["", ...series.map((row) => row.product)].map((code) => ({
          value: code,
          label: code ? fuelProductLabel(code) : "전체",
        }))}
        onPick={(code) => {
          setFilter(code);
          setCursor(undefined);
          setPage(-1);
        }}
      />
      <View style={[s.card, { backgroundColor: c.soft }]}>
        <Text style={{ color: c.muted }}>
          최저 {amount(min)} · 최고 {amount(max)} / L
        </Text>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="추이 그래프에서 가까운 관측값 확인"
          onLayout={(e) => setWidth(e.nativeEvent.layout.width)}
          onPress={(e) =>
            setCursor(
              from +
                ((to - from) * (e.nativeEvent.locationX - 6)) /
                  Math.max(1, width - 12),
            )
          }
        >
          <Svg pointerEvents="none" width="100%" height={160}>
            {[10, 80, 150].map((top) => (
              <Line
                key={top}
                x1={0}
                x2={width}
                y1={top}
                y2={top}
                stroke={c.line}
              />
            ))}
            {visible.map((row) => (
              <Path
                key={row.product}
                d={trendPath(row.points, x, y)}
                stroke={color(row.product)}
                fill="none"
                strokeWidth={2}
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            ))}
            {selected && (
              <>
                <Line
                  x1={x(selected.instant)}
                  x2={x(selected.instant)}
                  y1={0}
                  y2={160}
                  stroke={c.muted}
                  strokeDasharray="4 4"
                />
                <Circle
                  cx={x(selected.instant)}
                  cy={y(selected.price)}
                  r={5}
                  fill={c.primary}
                  stroke={c.surface}
                  strokeWidth={2}
                />
              </>
            )}
          </Svg>
        </Pressable>
        <View style={[s.row, { justifyContent: "space-between" }]}>
          {[from, (from + to) / 2, to].map((t) => (
            <Text key={t} style={{ color: c.muted }}>
              {fuelChartTime(t).slice(5, 10)}
            </Text>
          ))}
        </View>
        <Text style={{ color: c.muted }}>
          {selected
            ? fuelChartTime(selected.instant) + " 기준"
            : "그래프를 누르면 가까운 기록을 볼 수 있습니다."}
        </Text>
        {visible.map((row) => {
          const p = selected
            ? row.points.find((point) => point.instant === selected.instant)
            : row.points.at(-1);
          if (!p) return null;
          return (
            <View key={row.product} style={s.row}>
              <View
                style={{
                  width: 10,
                  height: 10,
                  borderRadius: 5,
                  backgroundColor: color(row.product),
                }}
              />
              <Text style={[s.strong, { color: c.text }]}>
                {fuelProductLabel(row.product)} {amount(p.price)}
              </Text>
              <Text style={{ color: c.muted }}>
                {fuelChartTime(p.instant).slice(5)}
              </Text>
            </View>
          );
        })}
        {selected && (
          <Action
            label="최근 관측값 보기"
            onPress={() => setCursor(undefined)}
          />
        )}
      </View>
      <Text style={[s.note, { color: c.muted }]}>
        한국 시각 · {fuelChartTime(from)} ~ {fuelChartTime(to)}
        {"\n"}최근 수집 성공{" "}
        {data.source_last_success_at
          ? fuelChartTime(data.source_last_success_at)
          : "확인되지 않음"}
        {"\n"}관측이 없는 날은 선이 끊깁니다. 최근 관측값과 현재 가격의 기준
        시각은 다를 수 있습니다.
      </Text>
      <Disclosure
        label={"관측값 표 " + points.length.toLocaleString("ko-KR") + "건"}
        open={page >= 0}
        onPress={() => setPage(page < 0 ? 0 : -1)}
      />
      {page >= 0 && (
        <>
          <Text style={{ color: c.muted }}>
            관측 시각 (한국) · 유종 · 가격 (원/L)
          </Text>
          {points.slice(page * size, (page + 1) * size).map((p) => (
            <View
              key={p.product_code + p.instant}
              style={[s.row, { justifyContent: "space-between" }]}
            >
              <Text style={{ color: c.muted }}>{fuelChartTime(p.instant)}</Text>
              <Text style={{ color: c.text }}>
                {fuelProductLabel(p.product_code)}
              </Text>
              <Text style={[s.strong, { color: c.primary }]}>
                {amount(p.price)}
              </Text>
            </View>
          ))}
          <View style={[s.row, { justifyContent: "space-between" }]}>
            <Action
              label="이전"
              disabled={!page}
              onPress={() => setPage(page - 1)}
            />
            <Text style={{ color: c.text }}>
              {page + 1} / {Math.ceil(points.length / size)}
            </Text>
            <Action
              label="다음"
              disabled={(page + 1) * size >= points.length}
              onPress={() => setPage(page + 1)}
            />
          </View>
        </>
      )}
    </>
  );
}
