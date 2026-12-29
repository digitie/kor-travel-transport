import { useMemo, useState } from "react";
import { ScrollView, Text, View } from "react-native";
import {
  PUBLIC_FUEL_PERIODS,
  daysBefore,
  formatPrice as money,
  plausiblePoints,
  trendSummary,
  historyPath,
  type PublicFuelPeriod,
  type PublicFuelTrendPoint as Point,
  type PublicFuelStatisticsView,
} from "@web/lib/public-fuel-statistics";
import { Action, Chip, useColors } from "../ui";
import { Card, Grid, Note, Status, signed, styles, useTrend } from "./common";
import { Chart, span, price } from "./Chart";

function Table({ points, daily }: { points: Point[]; daily: boolean }) {
  const c = useColors();
  const [page, setPage] = useState(0);
  const pages = Math.ceil(points.length / 15);
  const current = Math.min(page, pages - 1);
  const rows = [...points].reverse().slice(current * 15, current * 15 + 15);
  const headings = [
    daily ? "날짜" : "기간",
    "평균",
    "최저",
    "최고",
    daily ? "주유소" : "하루 평균 주유소",
  ];
  return (
    <>
      <Note>가격 단위는 원/L입니다. 좌우로 밀어 모든 열을 확인하세요.</Note>
      <ScrollView horizontal>
        <View>
          {[
            headings,
            ...rows.map((p) => [
              span(p),
              money(p.average_price),
              price(p.minimum_price),
              price(p.maximum_price),
              money(p.station_count),
            ]),
          ].map((row, i) => (
            <View
              key={i}
              accessible
              style={{
                flexDirection: "row",
                paddingVertical: 10,
                backgroundColor: i % 2 ? c.surface : c.soft,
              }}
            >
              {row.map((v, j) => (
                <Text
                  key={j}
                  style={{
                    width:
                      j === 0
                        ? daily
                          ? 100
                          : 193
                        : j === 4 && !daily
                          ? 126
                          : 76,
                    textAlign: j ? "right" : "left",
                    paddingHorizontal: 5,
                    color: j === 1 ? c.primary : c.text,
                    fontWeight: !i || j === 1 ? "700" : "400",
                  }}
                >
                  {v}
                </Text>
              ))}
            </View>
          ))}
        </View>
      </ScrollView>
      {pages > 1 && (
        <View style={[styles.row, { justifyContent: "space-between" }]}>
          <Action
            label="이전"
            disabled={!current}
            onPress={() => setPage(current - 1)}
          />
          <Note>
            {current + 1} / {pages}
          </Note>
          <Action
            label="다음"
            disabled={current + 1 === pages}
            onPress={() => setPage(current + 1)}
          />
        </View>
      )}
    </>
  );
}

export function Trend({
  view,
  scope,
  region,
  to,
  label,
  onPeriod,
}: {
  view: PublicFuelStatisticsView;
  scope: string;
  region: string;
  to: string;
  label: string;
  onPeriod: (p: PublicFuelPeriod) => void;
}) {
  const [range, setRange] = useState(false);
  const [compare, setCompare] = useState(false);
  const [table, setTable] = useState(false);
  const { period, product } = view;
  const path = historyPath(scope, region, product, period, to);
  const query = useTrend(path);
  const data = query.data;
  const national = useTrend(
    compare && scope !== "nationwide" && data?.points.length
      ? historyPath("nationwide", "all", product, period, to)
      : null,
  );
  const points = useMemo(
    () => [...(data?.points ?? [])].sort((a, b) => a.day.localeCompare(b.day)),
    [data],
  );
  const cleaned = useMemo(() => plausiblePoints(points), [points]);
  const summary = useMemo(() => trendSummary(points), [points]);
  const comparison = useMemo(
    () =>
      national.data?.bucket === data?.bucket
        ? [...(national.data?.points ?? [])].sort((a, b) =>
            a.day.localeCompare(b.day),
          )
        : [],
    [national.data, data],
  );
  const daily = data?.bucket === "day";
  return (
    <Card title={label + " 가격 추이"}>
      <View style={styles.row}>
        {PUBLIC_FUEL_PERIODS.map(([p, name]) => (
          <Chip
            key={p}
            label={name}
            selected={period === p}
            onPress={() => onPeriod(p)}
          />
        ))}
      </View>
      <Status query={query} what="추이" />
      {data && !summary && (
        <Note>이 기간에는 가격 기록이 없습니다. 더 긴 기간을 골라 보세요.</Note>
      )}
      {data && summary && (
        <>
          <Grid
            rows={[
              [
                "최근 평균",
                money(summary.last.average_price) + "원",
                span(summary.last),
              ],
              [
                "기간 변화",
                summary.changePercent == null
                  ? "—"
                  : signed(summary.change) + "원",
                summary.changePercent == null
                  ? "비교할 기록 없음"
                  : span(summary.first) +
                    " 대비 " +
                    signed(summary.changePercent) +
                    "%",
              ],
              [
                "기간 최저가",
                summary.lowest ? money(summary.lowest.price) + "원" : "—",
                summary.lowest ? span(summary.lowest.point) : "미제공",
              ],
              [
                "기간 최고가",
                summary.highest ? money(summary.highest.price) + "원" : "—",
                summary.highest ? span(summary.highest.point) : "미제공",
              ],
            ]}
          />
          <Note>
            {data.from_day} ~ {data.to_day} · 기록 {summary.dayCount}일{"\n"}
            {daily
              ? "하루 마지막 수집 가격"
              : (data.bucket === "week" ? "주 단위(월요일 시작)" : "월 단위") +
                " · 하루 평균 가격들의 평균"}
          </Note>
          {period !== "all" &&
            data.from_day &&
            data.from_day > daysBefore(to, Number(period) - 1) && (
              <Note>
                이 기간의 첫 기록은 {data.from_day}입니다. 앞선 날짜에는 기록이
                없습니다.
              </Note>
            )}
          <View style={styles.row}>
            <Chip
              label="최저·최고 표시"
              selected={range}
              onPress={() => setRange(!range)}
            />
            {scope !== "nationwide" && (
              <Chip
                label="전국 평균 비교"
                selected={compare}
                onPress={() => setCompare(!compare)}
              />
            )}
          </View>
          {compare && scope !== "nationwide" && (
            <>
              <Status query={national} what="전국 평균" />
              {national.data && !comparison.length && (
                <Note>같은 집계 단위의 전국 기록이 없습니다.</Note>
              )}
            </>
          )}
          {range &&
            points.some(
              (p) => p.minimum_price == null || p.maximum_price == null,
            ) && <Note>일부 날짜의 최저·최고가는 제공되지 않습니다.</Note>}
          {cleaned.excluded > 0 && (
            <Note warning>
              평균과 크게 차이 나는 최저·최고 {cleaned.excluded}건은 입력 오류
              가능성이 있어 그래프와 요약에서 제외했습니다. 표에는 원본을
              표시합니다.
            </Note>
          )}
          <Chart
            key={path}
            points={cleaned.points}
            bucket={data.bucket}
            range={range}
            comparison={comparison}
          />
          <Action
            label={
              (daily ? "날짜별" : "기간별") +
              " 가격 표 " +
              points.length +
              "건 " +
              (table ? "접기" : "보기")
            }
            onPress={() => setTable(!table)}
          />
          {table && <Table key={path} points={points} daily={daily} />}
        </>
      )}
    </Card>
  );
}
