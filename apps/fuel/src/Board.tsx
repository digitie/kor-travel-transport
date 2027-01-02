import { useEffect, useRef, type ReactNode } from "react";
import {
  ActivityIndicator,
  FlatList,
  Pressable,
  Share,
  Text,
  View,
  useWindowDimensions,
} from "react-native";
import {
  ChevronDown,
  ChevronUp,
  Crosshair,
  Share2,
  BadgeCheck,
  ArrowDownWideNarrow,
} from "lucide-react-native";
import { useInfiniteQuery } from "@tanstack/react-query";
import {
  loadFuelRanking,
  fuelRankingScope,
} from "@web/lib/fuel-viewport-ranking";
import {
  sentBrands,
  type PublicFuelFilters,
} from "@web/lib/public-fuel-filters";
import { fuelProductLabel } from "@web/lib/transport-presentation";
import { hasFuelPrice, hasCoordinates } from "@web/lib/journey";
import { stationAppShare } from "@web/lib/fuel-station-links";
import { distanceKm } from "@web/lib/nearby";
import { request } from "./api";
import { Action, rowShape, Tool, useColors } from "./ui";
import type { Camera, Result, StationRef, Coord } from "./model";
type Row = StationRef & {
  name: string;
  address?: string | null;
  price: number | null;
  distance: number;
  cert?: boolean | null;
};
import { rankingArea, retryRead, readDelay } from "./model";
export function useRanking(
  camera: Camera,
  product: string,
  products: string[],
  filters: PublicFuelFilters,
  sorted: boolean,
) {
  const f = {
    ...filters,
    brands: sentBrands(filters, products),
    near_min: products.length === 1 ? filters.near_min : null,
  };
  return useInfiniteQuery({
    queryKey: [
      "ranking",
      rankingArea(camera, fuelRankingScope(camera)),
      product,
      f,
    ],
    enabled: sorted,
    retry: retryRead,
    retryDelay: readDelay,
    initialPageParam: 0,
    queryFn: ({ signal, pageParam }) =>
      loadFuelRanking(camera, product, pageParam, signal, f, request),
    getNextPageParam: (last, _all, offset) => {
      const next = offset + last.stations.length;
      return last.stations.length && next < last.total ? next : undefined;
    },
  });
}
type Props = {
  query: ReturnType<typeof useRanking>;
  pending: boolean;
  failed: boolean;
  retry: () => void;
  data?: Result;
  camera: Camera;
  product: string;
  products: string[];
  filters: PublicFuelFilters;
  sorted: boolean;
  toggle: () => void;
  choose: () => void;
  open: (s: StationRef) => void;
  center: (p: Coord) => void;
  bottom: number;
  expanded: boolean;
  fold: () => void;
  /** 내 차의 기름 종류로 보고 있다. */
  mine?: boolean;
  /** 목록 위에 두는 알림 카드 */
  notice?: ReactNode;
};
export function Board({
  query,
  pending,
  failed,
  retry,
  data,
  camera,
  product,
  products,
  filters,
  sorted,
  toggle,
  choose,
  open,
  center,
  bottom,
  expanded,
  fold,
  mine = false,
  notice,
}: Props) {
  const c = useColors(),
    size = useWindowDimensions();
  // 글자가 크면 제목과 단추를 두 줄로 나눈다.
  const large = size.fontScale >= 1.3;
  const list = useRef<FlatList<Row>>(null);
  const pages = query.data?.pages,
    first = pages?.[0];
  const mixed = pages?.some(
    (p) =>
      p.generation !== first?.generation ||
      p.cohortRevision !== first?.cohortRevision,
  );
  const scope = JSON.stringify([camera, product, filters, sorted]);
  useEffect(() => {
    list.current?.scrollToOffset({ offset: 0, animated: false });
  }, [scope]);
  const rows: Row[] = sorted
    ? mixed
      ? []
      : (pages?.flatMap((p) =>
          p.stations.map((s) => ({
            id: Number(s.station_key),
            coordinate: [s.longitude, s.latitude] as Coord,
            name: s.name,
            address: s.address,
            price: s.price,
            distance: s.distance_m,
            cert: s.is_kpetro,
          })),
        ) ?? [])
    : (data?.items ?? []).filter(hasCoordinates).map((s) => ({
        id: s.id,
        coordinate: [s.longitude!, s.latitude!],
        name: s.name,
        address: s.address,
        price:
          s.prices.find((x) => x.product_code === product && hasFuelPrice(x))
            ?.price ?? null,
        distance:
          distanceKm(
            { longitude: camera.center[0], latitude: camera.center[1] },
            { longitude: s.longitude!, latitude: s.latitude! },
          ) * 1000,
        cert: s.is_kpetro,
      }));
  const total = sorted ? first?.total : data?.total;
  const more = () => {
    if (
      sorted &&
      query.hasNextPage &&
      !mixed &&
      !query.isFetching &&
      !query.isError
    )
      void query.fetchNextPage();
  };
  const scopeName =
    sorted && fuelRankingScope(camera) === "radius_5km"
      ? "반경 5km"
      : "지도 범위";
  return (
    <View
      style={{
        paddingBottom: bottom,
        backgroundColor: c.surface,
        borderTopLeftRadius: 30,
        borderTopRightRadius: 30,
        elevation: 7,
      }}
    >
      <View
        style={{
          height: 4,
          width: 36,
          marginTop: 10,
          alignSelf: "center",
          backgroundColor: c.outline,
          borderRadius: 2,
        }}
      />
      {notice}
      <View
        style={{
          paddingHorizontal: 14,
          flexDirection: "row",
          flexWrap: large ? "wrap" : "nowrap",
          alignItems: "center",
          gap: 5,
          paddingVertical: 5,
        }}
      >
        <Pressable
          accessibilityRole="button"
          accessibilityState={{ expanded }}
          onPress={fold}
          style={{
            ...(large ? { width: "100%" } : { flex: 1 }),
            minHeight: 48,
            justifyContent: "center",
          }}
        >
          <Text
            numberOfLines={large ? 2 : 1}
            style={{ fontSize: 20, fontWeight: "800", color: c.text }}
          >
            {sorted ? "최저가순" : "주유소"}{" "}
            {total != null ? total.toLocaleString("ko-KR") + "곳" : ""}
          </Text>
          <Text style={{ fontSize: 12, color: c.muted }}>
            {scopeName}
            {mine
              ? ", 내 차의 " + fuelProductLabel(product)
              : sorted
                ? " · 같은 가격은 가까운 순"
                : ""}
          </Text>
        </Pressable>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel={"정렬 기준 유종, " + fuelProductLabel(product)}
          onPress={choose}
          style={({ pressed }) => ({
            minHeight: 48,
            flexDirection: "row",
            alignItems: "center",
            gap: 4,
            paddingLeft: 14,
            paddingRight: 10,
            borderRadius: pressed ? 14 : 24,
            backgroundColor: pressed ? c.pressed : c.tonal,
          })}
        >
          <Text style={{ color: c.text, fontWeight: "700" }}>
            {fuelProductLabel(product)}
          </Text>
          <ChevronDown size={18} color={c.text} />
        </Pressable>
        <Tool
          tonal
          icon={ArrowDownWideNarrow}
          label="최저가순"
          checked={sorted}
          on={sorted}
          onPress={toggle}
        />
        <Tool
          flat
          icon={expanded ? ChevronDown : ChevronUp}
          label={expanded ? "목록 접기" : "목록 펼치기"}
          onPress={fold}
        />
      </View>
      {expanded && (
        <FlatList
          ref={list}
          style={{ height: Math.min(302, size.height * 0.27) }}
          data={rows}
          keyExtractor={(r) => String(r.id)}
          onEndReachedThreshold={0.65}
          onEndReached={more}
          ListHeaderComponent={
            sorted && first?.stale ? (
              <Text style={{ paddingHorizontal: 18, color: c.danger }}>
                가격 갱신 지연
              </Text>
            ) : undefined
          }
          renderItem={({ item: r, index }) => (
            <View
              style={{
                flexDirection: "row",
                alignItems: "center",
                marginHorizontal: 12,
                marginBottom: 2,
                backgroundColor: c.soft,
                overflow: "hidden",
                ...rowShape(index === 0, index === rows.length - 1),
              }}
            >
              <Pressable
                accessibilityRole="button"
                onPress={() => open(r)}
                style={({ pressed }) => ({
                  flex: 1,
                  minHeight: 68,
                  gap: 4,
                  paddingLeft: 14,
                  paddingVertical: 8,
                  justifyContent: "center",
                  backgroundColor: pressed ? c.pressed : "transparent",
                })}
              >
                <View
                  style={{ flexDirection: "row", alignItems: "center", gap: 6 }}
                >
                  {sorted && (
                    <Text style={{ fontWeight: "900", color: c.primary }}>
                      {index + 1}
                    </Text>
                  )}
                  <Text
                    numberOfLines={large ? 2 : 1}
                    style={{
                      flexShrink: 1,
                      fontSize: 16,
                      color: c.text,
                      fontWeight: "700",
                    }}
                  >
                    {r.name}
                  </Text>
                  {r.cert && <BadgeCheck size={17} color={c.primary} />}
                </View>
                <Text
                  style={{ fontSize: 12, color: c.muted }}
                  numberOfLines={1}
                >
                  {r.distance < 1000
                    ? Math.round(r.distance) + "m"
                    : (r.distance / 1000).toFixed(1) + "km"}{" "}
                  · {r.address || "주소 미제공"}
                </Text>
              </Pressable>
              <Text
                style={{
                  fontWeight: "900",
                  fontSize: 20,
                  fontVariant: ["tabular-nums"],
                  color: sorted && index === 0 ? c.primary : c.text,
                  paddingHorizontal: 4,
                }}
              >
                {r.price?.toLocaleString("ko-KR") ?? "—"}
              </Text>
              <Tool
                flat
                label={r.name + " 지도 중심으로"}
                icon={Crosshair}
                onPress={() => center(r.coordinate)}
              />
              <Tool
                flat
                label={r.name + " 주소 공유"}
                icon={Share2}
                onPress={() => {
                  const s = stationAppShare({
                    ...r,
                    longitude: r.coordinate[0],
                    latitude: r.coordinate[1],
                  });
                  void Share.share({
                    message: [r.name, s.text, s.url].join("\n"),
                  }).catch(() => {});
                }}
              />
            </View>
          )}
          ListEmptyComponent={
            <View style={{ padding: 20, alignItems: "center" }}>
              {(sorted ? query.isFetching : pending) ? (
                <ActivityIndicator color={c.primary} />
              ) : (
                <Text style={{ color: c.muted }}>
                  {mixed
                    ? "가격이 갱신됐습니다. 다시 조회해 주세요."
                    : sorted && query.isError
                      ? "최저가 조회 실패"
                      : !sorted && failed
                        ? "주유소 조회 실패"
                        : !sorted && data?.clustered
                          ? "지도를 확대해 주세요."
                          : "조건에 맞는 주유소가 없습니다."}
                </Text>
              )}
            </View>
          }
          ListFooterComponent={
            !sorted && failed ? (
              <Action label="다시 조회" onPress={retry} />
            ) : sorted && (mixed || query.isError) ? (
              <Action label="다시 조회" onPress={() => void query.refetch()} />
            ) : sorted && query.hasNextPage ? (
              <Action
                label={query.isFetching ? "조회 중…" : "더 보기"}
                onPress={more}
              />
            ) : undefined
          }
        />
      )}
    </View>
  );
}
