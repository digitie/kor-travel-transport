import { useEffect, useState } from "react";
import { StyleSheet, Text, View } from "react-native";
import { Action, useColors } from "../ui";
import type { TransportError } from "@web/lib/journey";

export const styles = StyleSheet.create({
  row: { flexDirection: "row", flexWrap: "wrap", alignItems: "center", gap: 8 },
  card: { borderRadius: 24, padding: 16, gap: 10 },
  heading: { fontSize: 19, fontWeight: "800" },
  strong: { fontSize: 16, fontWeight: "700", fontVariant: ["tabular-nums"] },
  note: { fontSize: 13, lineHeight: 20 },
});

export const amount = (n: number) =>
  n.toLocaleString("ko-KR", { maximumFractionDigits: 2 }) + "원";

export function Retry({
  error,
  retry,
  label,
}: {
  error: Error;
  retry: () => void;
  label: string;
}) {
  const c = useColors();
  const { status, retryAfter } = error as Partial<TransportError>;
  const [seconds, setSeconds] = useState(
    Math.min(60, Math.ceil(retryAfter || 0)),
  );
  useEffect(() => {
    if (seconds <= 0) return;
    const timer = setTimeout(() => setSeconds(seconds - 1), 1000);
    return () => clearTimeout(timer);
  }, [seconds]);
  return (
    <View style={{ gap: 6 }}>
      <Text accessibilityRole="alert" style={{ color: c.danger }}>
        {label} 정보를 불러오지 못했습니다.
        {status === 504
          ? " 조회 시간이 초과됐습니다."
          : status === 503 && label === "가격 이력"
            ? " 성공한 수집 이력이 없습니다."
            : ""}
      </Text>
      <Action
        label={seconds > 0 ? seconds + "초 후 다시 조회" : label + " 다시 조회"}
        disabled={seconds > 0}
        onPress={retry}
      />
    </View>
  );
}
