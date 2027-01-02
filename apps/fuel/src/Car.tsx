import { useCallback, useState, type ReactNode } from "react";
import { Pressable, Text, View } from "react-native";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BatteryMedium,
  CarFront,
  ChevronDown,
  ChevronRight,
  Fuel,
  Gauge,
  MapPinOff,
  RefreshCw,
  TriangleAlert,
  Unlink,
  type LucideIcon,
} from "lucide-react-native";
import {
  basis,
  batteryText,
  burnsFuel,
  carFor,
  chargeable,
  chargeKnown,
  chargeText,
  chipText,
  failureOf,
  gone,
  hasNoCars,
  isReading,
  km,
  lowFuel,
  MY_CAR_FUELS,
  NO_CAR,
  noRange,
  NOT_REVOKED,
  noticeText,
  otherBasis,
  rangeFailed,
  reread,
  warningText,
  warningTone,
  type MyCar,
  type MyCarChange,
  type MyCarState,
} from "@web/lib/my-car";
import { car as api } from "./api";
import { connect, take } from "./carLink";
import { Action, Dialog, Page, rowShape, Sentence, useColors } from "./ui";

const key = ["car"];
type Busy = "connect" | "refresh" | "disconnect" | "change";
export type Mine = ReturnType<typeof useCar>;

/** 내 차의 값과 동작. 허용한 계정이 아니면 `data`가 null이고 아무것도 그리지 않는다. */
export function useCar() {
  const client = useQueryClient();
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState<Busy>();
  const query = useQuery<MyCarState | null>({
    queryKey: key,
    // 서버가 값을 다시 쓰는 시간과 같다.
    staleTime: 600000,
    // 첫 읽기가 길어지면 끝날 때까지 다시 확인한다.
    refetchInterval: ({ state }) =>
      state.data && isReading(state.data) ? 5000 : false,
    queryFn: async ({ signal }) => {
      try {
        return await api.read(signal);
      } catch (error) {
        if (gone(error)) return null;
        throw error;
      }
    },
  });
  /**
   * 요청을 보내기 전에 부른다. 답을 기다리는 사이 다른 답을 보였으면(쓸 수 없는 계정이 됨,
   * 연결을 끊음) 그 답을 버리고 다시 읽는다.
   */
  const begin = useCallback(() => {
    const count = () => client.getQueryState(key)?.dataUpdateCount;
    const started = count();
    return async (next: MyCarState | null) => {
      if (count() !== started)
        return client.invalidateQueries({ queryKey: key });
      await client.cancelQueries({ queryKey: key });
      client.setQueryData(key, next);
    };
  }, [client]);
  /** 현대자동차에서 돌아온 값을 마무리한다. 보여 줄 것이 있으면 true다. */
  const finish = useCallback(async () => {
    const back = take();
    if (!back) return false;
    setMessage("");
    const show = begin();
    try {
      if ("error" in back) setMessage(back.error);
      else {
        const next = await api.finish(back.code);
        await show(next.data);
        setMessage(next.message);
        return Boolean(client.getQueryData(key));
      }
    } catch (error) {
      setMessage(
        failureOf(
          error,
          "현대자동차에 연결하지 못했습니다. 다시 시도해 주세요.",
        ),
      );
      if (gone(error)) await show(null);
    }
    // 처음 읽기가 아직 끝나지 않았으면 함께 기다린다.
    const now = client.getQueryData(key);
    const next =
      now === undefined ? (await query.refetch({ cancelRefetch: false })).data : now;
    return Boolean(next);
  }, [begin, client, query.refetch]);
  async function run(
    kind: Busy,
    work: (show: ReturnType<typeof begin>) => Promise<void>,
    fallback: string,
  ) {
    if (busy) return;
    setBusy(kind);
    setMessage("");
    const show = begin();
    try {
      await work(show);
    } catch (error) {
      setMessage(failureOf(error, fallback));
      if (gone(error)) await show(null);
    }
    setBusy(undefined);
  }
  const data = query.data ?? undefined;
  return {
    data,
    loading: query.isPending,
    car: data && data.state !== "none" ? carFor("fuel", data.cars) : undefined,
    message,
    busy,
    finish,
    connect: () =>
      void run(
        "connect",
        connect,
        "연결을 시작하지 못했습니다. 다시 시도해 주세요.",
      ),
    refresh: () =>
      void run(
        "refresh",
        (show) => reread(api, show),
        "새 값을 읽지 못했습니다. 잠시 뒤 다시 시도해 주세요.",
      ),
    change: (id: string, values: MyCarChange) =>
      void run(
        "change",
        async (show) => show(await api.change(id, values)),
        "바꾸지 못했습니다. 다시 시도해 주세요.",
      ),
    disconnect: () =>
      void run(
        "disconnect",
        async (show) => {
          const revoked = await api.disconnect();
          await show(NO_CAR);
          if (!revoked) setMessage(NOT_REVOKED);
        },
        "연결을 끊지 못했습니다. 다시 시도해 주세요.",
      ),
  };
}

const warned = ({ data, car }: Mine) =>
  data?.state === "connected" && car !== undefined && lowFuel(car);

/** 지도 위 단추. 주유 경고등이 켜지면 색과 그림을 바꾼다. */
export function CarPill({
  mine,
  onPress,
}: {
  mine: Mine;
  onPress: () => void;
}) {
  const c = useColors();
  if (!mine.data) return null;
  const warn = warned(mine),
    Icon = warn ? Fuel : CarFront,
    label = chipText("fuel", mine.data);
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={warn ? label + ", 주유 경고등이 켜졌습니다" : label}
      onPress={onPress}
      style={({ pressed }) => ({
        minHeight: 48,
        borderRadius: pressed ? 14 : 24,
        backgroundColor: warn
          ? pressed
            ? c.warnPressed
            : c.warnTint
          : pressed
            ? c.pressed
            : c.surface,
        paddingHorizontal: 14,
        paddingVertical: 8,
        flexDirection: "row",
        alignItems: "center",
        gap: 6,
        elevation: 3,
      })}
    >
      <Icon size={18} color={warn ? c.warn : c.text} />
      <Text
        style={{
          color: warn ? c.warn : c.text,
          fontWeight: "700",
          fontSize: 14,
        }}
      >
        {label}
      </Text>
    </Pressable>
  );
}

/** 주유 경고등이 켜졌을 때만 목록 위에 보이는 카드. */
export function CarNotice({
  mine,
  onPress,
}: {
  mine: Mine;
  onPress: () => void;
}) {
  const c = useColors();
  const { car } = mine;
  if (!car || !warned(mine)) return null;
  return (
    <Pressable
      accessibilityRole="button"
      onPress={onPress}
      style={({ pressed }) => ({
        flexDirection: "row",
        alignItems: "center",
        gap: 12,
        minHeight: 64,
        marginHorizontal: 12,
        marginTop: 10,
        paddingHorizontal: 18,
        paddingVertical: 10,
        borderRadius: pressed ? 14 : 24,
        backgroundColor: pressed ? c.warnPressed : c.warnTint,
      })}
    >
      <Fuel size={24} color={c.warn} />
      <View style={{ flex: 1, gap: 2 }}>
        <Text style={{ color: c.warn, fontSize: 16, fontWeight: "800" }}>
          주유 경고등이 켜졌습니다
        </Text>
        <Text style={{ color: c.text, fontSize: 13 }}>
          {car.name}{" "}
          {car.range_km === null
            ? noRange(car)
            : `주행 가능 ${km(car.range_km)}, ${basis(car.range_at)}`}
        </Text>
      </View>
      <ChevronRight size={20} color={c.warn} />
    </Pressable>
  );
}

const reads: [LucideIcon, string][] = [
  [Gauge, "주행 가능 거리와 누적 주행 거리"],
  [BatteryMedium, "배터리 잔량과 충전 상태(전기차)"],
  [TriangleAlert, "경고등"],
];
export function CarPage({
  mine,
  data,
  onFuel,
  onClose,
}: {
  mine: Mine;
  data: MyCarState;
  onFuel: (id: string) => void;
  onClose: () => void;
}) {
  const c = useColors();
  const { busy } = mine;
  const [asking, setAsking] = useState(false);
  const message = mine.message || noticeText(data);
  const quiet = { color: c.muted, fontSize: 14, lineHeight: 21 };
  return (
    <Page
      title="내 차"
      onClose={onClose}
      footer={
        data.state === "none" ? (
          <>
            <Action
              primary
              large
              label="현대자동차 계정으로 연결"
              disabled={Boolean(busy)}
              busy={busy === "connect"}
              onPress={mine.connect}
            />
            <Sentence style={{ ...quiet, textAlign: "center" }}>
              언제든 연결을 끊을 수 있습니다. 끊으면 차 정보도 지웁니다.
            </Sentence>
          </>
        ) : (
          <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 10 }}>
            {data.state === "connected" && (
              <View style={{ flexGrow: 1, flexBasis: 140 }}>
                <Action
                  large
                  icon={RefreshCw}
                  label="다시 읽기"
                  disabled={Boolean(busy)}
                  busy={busy === "refresh"}
                  onPress={mine.refresh}
                />
              </View>
            )}
            <View style={{ flexGrow: 1, flexBasis: 140 }}>
              <Action
                danger
                large
                icon={Unlink}
                label="연결 끊기"
                disabled={Boolean(busy)}
                busy={busy === "disconnect"}
                onPress={() => setAsking(true)}
              />
            </View>
          </View>
        )
      }
    >
      {!!message && (
        <Sentence
          accessibilityLiveRegion="polite"
          style={{ color: c.text, fontSize: 15, fontWeight: "700" }}
        >
          {message}
        </Sentence>
      )}
      {data.state === "none" ? (
        <>
          <Sentence
            style={{
              color: c.text,
              fontSize: 24,
              fontWeight: "800",
              lineHeight: 32,
            }}
          >
            블루링크에 등록한 차를 연결하세요
          </Sentence>
          <Sentence style={{ color: c.muted, fontSize: 16, lineHeight: 24 }}>
            여행하는 날 주행 가능 거리를 보고, 충전소와 주유소를 바로 찾을 수
            있습니다.
          </Sentence>
          <Facts title="읽는 정보" items={reads} />
          <Facts
            title="읽지 않는 정보"
            items={[[MapPinOff, "차의 위치와 운행 기록"]]}
          />
        </>
      ) : (
        <>
          {data.state === "expired" && (
            <View
              style={{
                gap: 8,
                padding: 20,
                borderRadius: 28,
                backgroundColor: c.warnTint,
              }}
            >
              <Text style={{ color: c.warn, fontSize: 18, fontWeight: "800" }}>
                연결이 끊겼습니다
              </Text>
              <Sentence style={{ color: c.text, fontSize: 15, lineHeight: 22 }}>
                현대자동차 로그인이 만료됐습니다. 다시 연결하면 이어서 볼 수
                있습니다.
              </Sentence>
              <Action
                primary
                large
                label="다시 연결"
                disabled={Boolean(busy)}
                busy={busy === "connect"}
                onPress={mine.connect}
              />
            </View>
          )}
          {data.cars.map((car) => (
            <CarCard
              key={car.id}
              car={car}
              denied={data.notice === "consent"}
              disabled={Boolean(busy)}
              onPrimary={() => mine.change(car.id, { primary: true })}
              onFuel={() => onFuel(car.id)}
            />
          ))}
          {hasNoCars(data) && (
            <Text style={{ color: c.text, fontSize: 16 }}>
              블루링크에 등록한 차가 없습니다.
            </Text>
          )}
        </>
      )}
      {(data.state === "none" || data.cars.length > 0) && (
        <Sentence style={quiet}>
          차가 시동을 끌 때 보낸 값입니다. 달리는 동안에는 바뀌지 않습니다.
        </Sentence>
      )}
      {asking && (
        <Dialog
          title="연결을 끊을까요?"
          message="저장한 차 정보도 지웁니다."
          confirm="연결 끊기"
          onConfirm={mine.disconnect}
          onClose={() => setAsking(false)}
        />
      )}
    </Page>
  );
}

function Facts({
  title,
  items,
}: {
  title: string;
  items: [LucideIcon, string][];
}) {
  const c = useColors();
  return (
    <View style={{ gap: 2, marginTop: 8 }}>
      <Text
        accessibilityRole="header"
        style={{
          color: c.muted,
          fontSize: 14,
          fontWeight: "700",
          marginBottom: 6,
        }}
      >
        {title}
      </Text>
      {items.map(([Icon, text], i) => (
        <View
          key={text}
          style={{
            flexDirection: "row",
            alignItems: "center",
            gap: 14,
            minHeight: 56,
            paddingHorizontal: 18,
            paddingVertical: 10,
            backgroundColor: c.soft,
            ...rowShape(i === 0, i === items.length - 1),
          }}
        >
          <Icon size={22} color={c.primary} />
          <Text style={{ flex: 1, color: c.text, fontSize: 16 }}>{text}</Text>
        </View>
      ))}
    </View>
  );
}

function Line({ label, children }: { label: string; children: ReactNode }) {
  const c = useColors();
  return (
    <View
      style={{
        flexDirection: "row",
        flexWrap: "wrap",
        alignItems: "center",
        // 줄바꿈이 켜진 줄은 이것이 없으면 글자가 48 높이의 위쪽에 붙는다.
        alignContent: "center",
        justifyContent: "space-between",
        columnGap: 8,
        minHeight: 48,
      }}
    >
      <Text style={{ color: c.muted, fontSize: 15 }}>{label}</Text>
      {children}
    </View>
  );
}

function CarCard({
  car,
  denied,
  disabled,
  onPrimary,
  onFuel,
}: {
  car: MyCar;
  /** 정보 제공에 동의하지 않았다. 까닭은 화면 위에 있다. */
  denied: boolean;
  disabled: boolean;
  onPrimary: () => void;
  onFuel: () => void;
}) {
  const c = useColors();
  const quiet = { color: c.muted, fontSize: 14, lineHeight: 21 };
  const value = { color: c.text, fontSize: 15, fontWeight: "700" } as const;
  const fuel =
    MY_CAR_FUELS.find(({ code }) => code === car.fuel)?.label ?? "고르지 않음";
  return (
    <View
      style={{
        gap: 4,
        padding: 20,
        borderRadius: 28,
        backgroundColor: c.soft,
      }}
    >
      <View
        style={{
          flexDirection: "row",
          alignItems: "center",
          gap: 8,
          minHeight: 48,
        }}
      >
        <Text
          accessibilityRole="header"
          style={{ flex: 1, color: c.text, fontSize: 18, fontWeight: "700" }}
        >
          {car.name}
        </Text>
        {car.primary ? (
          <View
            style={{
              paddingHorizontal: 12,
              paddingVertical: 6,
              borderRadius: 14,
              backgroundColor: c.tint,
            }}
          >
            <Text style={{ color: c.onTint, fontSize: 13, fontWeight: "700" }}>
              대표 차
            </Text>
          </View>
        ) : (
          <Action
            text
            label="대표 차로"
            disabled={disabled}
            onPress={onPrimary}
          />
        )}
      </View>
      {car.range_km === null ? (
        <>
          <Text style={{ color: c.text, fontSize: 24, fontWeight: "800" }}>
            {noRange(car)}
          </Text>
          {!denied && !rangeFailed(car) && (
            <Sentence style={quiet}>
              현대자동차가 값을 보내지 않았습니다. 오래 운행하지 않은 차는 값이
              없을 수 있습니다. 차를 한 번 운행한 뒤 다시 읽어 주세요.
            </Sentence>
          )}
        </>
      ) : (
        <>
          <Text
            style={{
              color: c.text,
              fontSize: 44,
              fontWeight: "800",
              letterSpacing: -1,
            }}
          >
            {km(car.range_km)}
          </Text>
          <Text style={quiet}>주행 가능 거리, {basis(car.range_at)}</Text>
        </>
      )}
      {chargeable(car) && (
        <View style={{ gap: 8, marginTop: 10 }}>
          <View
            style={{ flexDirection: "row", justifyContent: "space-between" }}
          >
            <Text style={{ color: c.muted, fontSize: 15 }}>배터리</Text>
            <Text
              style={{
                ...value,
                color: car.battery_percent === null ? c.muted : c.text,
              }}
            >
              {batteryText(car)}
            </Text>
          </View>
          {car.battery_percent !== null && (
            <View
              style={{
                height: 12,
                borderRadius: 6,
                overflow: "hidden",
                backgroundColor: c.line,
              }}
            >
              <View
                style={{
                  width: `${car.battery_percent}%`,
                  height: 12,
                  borderRadius: 6,
                  backgroundColor: c.ok,
                }}
              />
            </View>
          )}
          {car.battery_percent !== null && otherBasis(car.battery_at, car) && (
            <Text style={quiet}>{basis(car.battery_at)}</Text>
          )}
        </View>
      )}
      <View style={{ marginTop: 8 }}>
        {chargeable(car) && (
          <Line label="충전">
            <View style={{ alignItems: "flex-end" }}>
              <Text style={value}>{chargeText(car)}</Text>
              {chargeKnown(car) && otherBasis(car.charge_at, car) && (
                <Text style={quiet}>{basis(car.charge_at)}</Text>
              )}
            </View>
          </Line>
        )}
        {burnsFuel(car) && (
          <Line label="기름 종류">
            <Pressable
              accessibilityRole="button"
              accessibilityLabel={`${car.name} 기름 종류, ${fuel}`}
              accessibilityState={{ disabled }}
              disabled={disabled}
              onPress={onFuel}
              style={({ pressed }) => ({
                minHeight: 48,
                flexDirection: "row",
                alignItems: "center",
                gap: 4,
                paddingLeft: 16,
                paddingRight: 10,
                borderRadius: pressed ? 14 : 24,
                backgroundColor: pressed ? c.pressed : c.tonal,
              })}
            >
              <Text style={value}>{fuel}</Text>
              <ChevronDown size={18} color={c.text} />
            </Pressable>
          </Line>
        )}
        <Line label="경고등">
          <Text
            style={{
              ...value,
              flexShrink: 1,
              color: { on: c.warn, unknown: c.muted, none: c.text }[
                warningTone(car) ?? "none"
              ],
            }}
          >
            {warningText(car)}
          </Text>
        </Line>
        {car.odometer_km !== null && (
          <Line label="누적 주행 거리">
            <View style={{ alignItems: "flex-end" }}>
              <Text style={value}>{km(car.odometer_km)}</Text>
              {otherBasis(car.odometer_at, car) && (
                <Text style={quiet}>{basis(car.odometer_at)}</Text>
              )}
            </View>
          </Line>
        )}
      </View>
    </View>
  );
}
