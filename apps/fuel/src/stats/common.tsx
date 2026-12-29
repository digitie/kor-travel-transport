import { useEffect, useState, type ReactNode } from "react";
import { ActivityIndicator, Text, View, StyleSheet } from "react-native";
import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import {
  formatPrice,
  trendSchema,
  statisticsSchema,
  type PublicFuelTrend,
  type PublicFuelStatistics,
} from "@web/lib/public-fuel-statistics";
import { Action, useColors } from "../ui";
import { get } from "../api";

export { ORIGIN as origin } from "../api";
export const signed = (n: number) =>
  (n > 0 ? "+" : n < 0 ? "−" : "±") + formatPrice(Math.abs(n));
export const styles = StyleSheet.create({
  row: { flexDirection: "row", flexWrap: "wrap", gap: 6, alignItems: "center" },
  card: { padding: 14, borderRadius: 24, gap: 10 },
  title: { fontSize: 18, fontWeight: "700" },
});
type Failure = Error & {
  status?: number;
  retryAfter?: number;
  requestId?: string;
};
function useResource<T>(path: string | null, parse: (raw: unknown) => T) {
  return useQuery<T, Failure>({
    queryKey: ["fuel-statistics", path],
    enabled: !!path,
    staleTime: 60000,
    refetchInterval: 600000,
    queryFn: async ({ signal }) => {
      const controller = new AbortController();
      const abort = () => controller.abort();
      signal.addEventListener("abort", abort);
      let timedOut = false;
      const timer = setTimeout(() => {
        timedOut = true;
        abort();
      }, 40000);
      try {
        return parse(await get<unknown>(path!, controller.signal));
      } catch (error) {
        if (timedOut)
          throw Object.assign(new Error("통계 조회 시간 초과"), {
            name: "TimeoutError",
          });
        throw error;
      } finally {
        clearTimeout(timer);
        signal.removeEventListener("abort", abort);
      }
    },
    retry: (n, e) =>
      n === 0 && [429, 503].includes(e.status ?? 0) && (e.retryAfter ?? 0) <= 5,
    retryDelay: (_, e) => (e.retryAfter || 3) * 1000 * (1 + Math.random()),
  });
}
export const useCurrent = (path: string | null) =>
  useResource<PublicFuelStatistics>(path, (raw) => statisticsSchema.parse(raw));
export const useTrend = (path: string | null) =>
  useResource<PublicFuelTrend>(path, (raw) => trendSchema.parse(raw));

export function Status({
  query,
  what,
}: {
  query: UseQueryResult<unknown, Failure>;
  what: string;
}) {
  const c = useColors();
  const [now, tick] = useState(Date.now);
  const error = query.error;
  const status = error?.status ?? 0;
  const busy = [429, 503].includes(status);
  const slow = [502, 504].includes(status) || error?.name === "TimeoutError";
  const delay = Math.min(
    60,
    Math.max(error?.retryAfter ?? 0, busy || slow ? 5 : 0),
  );
  const until = query.errorUpdatedAt + delay * 1000;
  useEffect(() => {
    if (until <= Date.now()) return;
    tick(Date.now());
    const timer = setInterval(() => {
      tick(Date.now());
      if (Date.now() >= until) clearInterval(timer);
    }, 1000);
    return () => clearInterval(timer);
  }, [until]);
  if (query.isPaused) return <Note>인터넷 연결을 기다리는 중입니다.</Note>;
  if (query.isPending || (query.isFetching && error))
    return (
      <View style={styles.row}>
        <ActivityIndicator color={c.primary} />
        <Note>
          {what} {query.failureCount ? "다시 조회 중…" : "불러오는 중…"}
        </Note>
      </View>
    );
  if (!error) return null;
  const seconds = Math.ceil((until - Math.max(now, Date.now())) / 1000);
  return (
    <>
      <Note warning>
        {what} 조회 실패 ·{" "}
        {busy
          ? "조회가 몰리고 있습니다."
          : slow
            ? "서버 응답이 늦습니다."
            : error.name === "ZodError"
              ? "받은 통계 형식이 올바르지 않습니다."
              : "연결을 확인해 주세요."}
        {query.data ? " 이전 값을 표시합니다." : ""}
        {error.requestId ? " 요청 번호 " + error.requestId : ""}
      </Note>
      <Action
        disabled={seconds > 0}
        label={seconds > 0 ? seconds + "초 후 재시도" : what + " 다시 조회"}
        onPress={() => void query.refetch()}
      />
    </>
  );
}

export function Note({
  children,
  warning,
}: {
  children: ReactNode;
  warning?: boolean;
}) {
  const c = useColors();
  return (
    <Text
      accessibilityLiveRegion={warning ? "polite" : "none"}
      style={{
        color: warning ? c.danger : c.muted,
        fontSize: 13,
        lineHeight: 20,
      }}
    >
      {children}
    </Text>
  );
}
export function Card({
  title,
  children,
}: {
  title: string;
  children: ReactNode;
}) {
  const c = useColors();
  return (
    <View
      style={[
        styles.card,
        { backgroundColor: c.surface, borderWidth: 1, borderColor: c.line },
      ]}
    >
      <Text
        accessibilityRole="header"
        style={[styles.title, { color: c.text }]}
      >
        {title}
      </Text>
      {children}
    </View>
  );
}
export function Grid({ rows }: { rows: [string, string, string][] }) {
  const c = useColors();
  return (
    <View style={styles.row}>
      {rows.map(([label, value, caption], i) => (
        <View
          key={label}
          accessible
          style={{
            backgroundColor: i ? c.soft : c.tint,
            borderRadius: 18,
            padding: 12,
            flexBasis: "46%",
            flexGrow: 1,
            gap: 3,
            alignSelf: "stretch",
          }}
        >
          <Note>{label}</Note>
          <Text
            style={{
              color: i ? c.text : c.primary,
              fontSize: 21,
              fontWeight: "800",
              fontVariant: ["tabular-nums"],
            }}
          >
            {value}
          </Text>
          <Note>{caption}</Note>
        </View>
      ))}
    </View>
  );
}
