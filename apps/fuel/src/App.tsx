import { useState, useEffect, useRef, useCallback } from "react";
import {
  View,
  Text,
  Pressable,
  Alert,
  ToastAndroid,
  ActivityIndicator,
  Linking,
  AppState,
} from "react-native";
import {
  SafeAreaProvider,
  useSafeAreaInsets,
} from "react-native-safe-area-context";
import {
  QueryClient,
  QueryClientProvider,
  useQuery,
  useMutation,
  focusManager,
} from "@tanstack/react-query";
import { StatusBar } from "expo-status-bar";
import * as Location from "expo-location";
import storage from "@react-native-async-storage/async-storage";
import {
  ChartColumn,
  Layers,
  LocateFixed,
  ChevronDown,
  MapPin,
  RefreshCw,
  SlidersHorizontal,
  ChartNoAxesCombined,
  X,
  ClockAlert,
} from "lucide-react-native";
import type { VWorldMapHandle } from "vworld-map-rn";
import {
  publicFuelFilterQuery,
  activeFilterCount,
} from "@web/lib/public-fuel-filters";
import { fuelProductLabel } from "@web/lib/transport-presentation";
import { FUEL_CHART_ORDER } from "@web/lib/fuel-chart-model";
import { publicFuelPricesStale } from "@web/lib/public-fuel-freshness";
import { displayedRegion } from "@web/lib/fuel-price-distribution";
import type { PublicFuelStatisticsView } from "@web/lib/public-fuel-statistics";
import { useColors, Action, Sheet, Tool } from "./ui";
import { get, refresh } from "./api";
import { MapCanvas, type MapKind } from "./Map";
import { Board, useRanking } from "./Board";
import { Filters, Regions, type Region } from "./Filters";
import { Station } from "./Station";
import { ViewportStats } from "./ViewportStats";
import { Statistics } from "./Statistics";
import {
  defaultCamera,
  visibleRanked,
  retryRead,
  readDelay,
  preferences,
  parseLink,
  placesPath,
  boundsOf,
  type Coord,
  type StationRef,
  type Result,
} from "./model";
const client = new QueryClient({
  defaultOptions: { queries: { retry: 1, staleTime: 30000 } },
});
const prefKey = "fuel.v1";
const toast = (message: string) =>
  ToastAndroid.show(message, ToastAndroid.LONG);
const modes = {
  auto: "기기 설정",
  base: "일반",
  midnight: "야간",
  gray: "회색",
  satellite: "위성",
  hybrid: "위성 + 지명",
};
type Page =
  | "filters"
  | "region"
  | "order"
  | "style"
  | "stats"
  | "area"
  | "station"
  | "overlap";
type Prefs = ReturnType<typeof preferences>;
export default function App() {
  const [saved, setSaved] = useState<Prefs>();
  const [entry, setEntry] = useState<{
    route: ReturnType<typeof parseLink>;
    sequence: number;
  }>();
  useEffect(() => {
    let live = true,
      incoming = false;
    function receive(url: string | null) {
      if (!live) return;
      const route = url ? parseLink(url) : null;
      if (url && !route) toast("유효하지 않은 유가 지도 링크입니다.");
      setEntry((old) =>
        url && !route && old
          ? old
          : { route, sequence: (old?.sequence ?? 0) + 1 },
      );
    }
    const sub = Linking.addEventListener("url", ({ url }) => {
      incoming = true;
      receive(url ?? null);
    });
    void Linking.getInitialURL()
      .catch(() => null)
      .then((url) => {
        if (!incoming) receive(url ?? null);
      });
    return () => {
      live = false;
      sub.remove();
    };
  }, []);
  useEffect(() => {
    storage
      .getItem(prefKey)
      .then((v) => setSaved(preferences(v)))
      .catch(() => setSaved(preferences(null)));
    const sub = AppState.addEventListener("change", (s) =>
      focusManager.setFocused(s === "active"),
    );
    return () => sub.remove();
  }, []);
  return (
    <QueryClientProvider client={client}>
      <SafeAreaProvider>
        <StatusBar style="auto" />
        {saved && entry ? (
          <Home
            key={entry.sequence}
            route={entry.route}
            saved={saved}
            persist={setSaved}
          />
        ) : (
          <ActivityIndicator />
        )}
      </SafeAreaProvider>
    </QueryClientProvider>
  );
}
function Home({
  saved,
  route,
  persist,
}: {
  saved: Prefs;
  route: ReturnType<typeof parseLink>;
  persist: (p: Prefs) => void;
}) {
  const target = route?.kind === "station" ? route.station : undefined;
  const initial = useRef(
    target
      ? {
          center: target.coordinate,
          zoom: 16,
          bounds: {
            west: target.coordinate[0] - 0.004,
            east: target.coordinate[0] + 0.004,
            south: target.coordinate[1] - 0.005,
            north: target.coordinate[1] + 0.005,
          },
        }
      : defaultCamera,
  ).current;
  const linked = route && route.kind !== "stats" ? route.product : null;
  const c = useColors(),
    safe = useSafeAreaInsets(),
    map = useRef<VWorldMapHandle>(null);
  const [camera, setCamera] = useState(initial),
    [pos, setPos] = useState<Coord>();
  const [prefs, setPrefs] = useState(saved),
    [linkProduct, setLinkProduct] = useState<string | null>(linked);
  const [style, setStyle] = useState<MapKind>("auto"),
    [page, setPage] = useState<Page | undefined>(
      target ? "station" : route?.kind === "stats" ? "stats" : undefined,
    ),
    [expanded, setExpanded] = useState(true);
  const [station, setStation] = useState<StationRef | undefined>(target),
    [near, setNear] = useState<StationRef[]>([]);
  const [stats, setStats] = useState<PublicFuelStatisticsView | undefined>(
      route?.kind === "stats" ? route.view : undefined,
    ),
    [order, setOrder] = useState(linked ?? "B027");
  const [region, setRegion] = useState<Region | null>(null),
    [error, setError] = useState(false),
    [locating, setLocating] = useState(false);
  const [mapKey, setMapKey] = useState(0);
  const watch = useRef<Location.LocationSubscription | null>(null);
  const products = linkProduct ? [linkProduct] : prefs.products,
    filters = prefs.filters;
  const choices = FUEL_CHART_ORDER.filter(
    (code) => !products.length || products.includes(code),
  );
  const product = choices.includes(order) ? order : (choices[0] ?? "B027");
  const filterQuery = publicFuelFilterQuery(filters, products);
  const path = placesPath(camera, products, filters);
  const ranking = useRanking(camera, product, products, filters, prefs.sorted);
  const markerScope = JSON.stringify([products, filterQuery]);
  const [previous, setPrevious] = useState<{
    scope: string;
    result: Result;
    at: number;
  }>();
  const query = useQuery({
    retry: retryRead,
    retryDelay: readDelay,
    queryKey: ["places", path],
    queryFn: ({ signal }) => get<Result>(path, signal),
  });
  const data = query.data;
  useEffect(() => {
    if (data)
      setPrevious({
        scope: markerScope,
        result: data,
        at: query.dataUpdatedAt,
      });
  }, [markerScope, data, query.dataUpdatedAt]);
  useEffect(() => {
    if (!previous) return;
    const timer = setTimeout(
      () => setPrevious(undefined),
      Math.max(0, previous.at + 120000 - Date.now()),
    );
    return () => clearTimeout(timer);
  }, [previous]);
  const retained =
    !data &&
    previous?.scope === markerScope &&
    Date.now() - previous.at < 120000
      ? previous.result.items
      : undefined;
  const stale = data
    ? publicFuelPricesStale(data)
    : retained && previous
      ? publicFuelPricesStale(previous.result)
      : false;
  const ranked =
    !data && prefs.sorted && !ranking.data?.pages[0]?.stale
      ? visibleRanked(ranking.data?.pages[0]?.stations ?? [], camera)
      : [];
  const active = displayedRegion(
    region ?? undefined,
    data?.fuel_viewport_sigungu ?? [],
    data?.fuel_center_sigungu,
  );
  const count = activeFilterCount(filters, products);
  const updating = useMutation({
    mutationFn: refresh,
    onSuccess: ({ results }) => {
      const n = results.filter(
        (r) => r.status === "updated" || r.status === "unchanged",
      ).length;
      toast(
        n
          ? "가격 확인 완료 · " +
              n +
              "곳" +
              (results.length > n ? " / 전체 " + results.length + "곳" : "")
          : results.some(
                (r) => r.status === "cooldown" || r.status === "rate_limited",
              )
            ? "잠시 후 다시 시도해 주세요."
            : "갱신 가능한 가격이 없습니다.",
      );
      void client.invalidateQueries();
    },
    onError: (e) => toast(e.message),
  });
  const center = useCallback(
    (p: Coord) => map.current?.flyTo({ center: p, zoom: 16, durationMs: 200 }),
    [],
  );
  const open = useCallback((item: StationRef) => {
    setStation(item);
    setPage("station");
  }, []);
  const showStats = (code: string) => {
    setStats(undefined);
    setOrder(code);
    setPage("stats");
  };
  const close = () => setPage(undefined);
  const save = (next: Prefs) => {
    setPrefs(next);
    persist(next);
    void storage
      .setItem(prefKey, JSON.stringify(next))
      .catch(() => toast("필터를 저장하지 못했습니다."));
  };
  useEffect(() => {
    storage
      .getItem("fuel.map")
      .then((v) => {
        if (v && Object.hasOwn(modes, v)) setStyle(v as MapKind);
      })
      .catch(() => {});
  }, []);
  const mounted = useRef(false);
  const locate = useCallback(async (automatic = false) => {
    setLocating(true);
    try {
      const prior = await Location.getForegroundPermissionsAsync();
      if (automatic && prior.status === "denied") return;
      const perm = prior.granted
        ? prior
        : await Location.requestForegroundPermissionsAsync();
      if (!mounted.current || (automatic && !perm.granted)) return;
      if (!perm.granted) {
        Alert.alert(
          "현재 위치 사용",
          "위치 권한을 허용하면 내 주변의 주유소를 찾을 수 있어요.",
          [
            { text: "닫기" },
            {
              text: "설정",
              onPress: () => {
                void Linking.openSettings();
              },
            },
          ],
        );
        return;
      }
      if (!(await Location.hasServicesEnabledAsync())) {
        toast("기기의 위치 기능을 켜 주세요.");
        return;
      }
      const {
        coords: { longitude: x, latitude: y },
      } = await Promise.race([
        Location.getCurrentPositionAsync({
          accuracy: Location.Accuracy.Balanced,
        }),
        new Promise<never>((_, reject) =>
          setTimeout(() => reject(Error()), 15000),
        ),
      ]);
      if (!mounted.current) return;
      if (x < 124 || x > 132 || y < 32 || y > 39.5) {
        toast("국내에서만 주변 유가를 확인할 수 있습니다.");
        return;
      }
      setRegion(null);
      setPos([x, y]);
      if (automatic) {
        setCamera({
          center: [x, y],
          zoom: 14,
          bounds: {
            west: x - 0.011,
            east: x + 0.011,
            south: y - 0.014,
            north: y + 0.014,
          },
        });
        setMapKey((k) => k + 1);
      } else map.current?.flyTo({ center: [x, y], zoom: 14, durationMs: 200 });

      watch.current?.remove();
      const watcher = await Location.watchPositionAsync(
        { distanceInterval: 20, accuracy: Location.Accuracy.Balanced },
        ({ coords }) => setPos([coords.longitude, coords.latitude]),
      );
      if (mounted.current) watch.current = watcher;
      else watcher.remove();
    } catch {
      toast("위치를 확인할 수 없습니다. 다시 시도해 주세요.");
    } finally {
      setLocating(false);
    }
  }, []);
  useEffect(() => {
    mounted.current = true;
    if (!route || route.kind === "map") void locate(true);
    return () => {
      mounted.current = false;
      watch.current?.remove();
    };
  }, [locate, route]);
  function pick(r: Region | null) {
    setRegion(r);
    if (r) {
      const { west, east, north, south } = r.bounds;
      map.current?.fitBounds(
        { sw: [west, south], ne: [east, north] },
        {
          paddingPx: { top: 100, bottom: 50, left: 30, right: 30 },
          durationMs: 200,
        },
      );
    }
    close();
  }
  function choose(list: StationRef[]) {
    if (list.length === 1) open(list[0]);
    else if (list.length) {
      setNear(list);
      setPage("overlap");
    }
  }
  const productName = products.length
    ? fuelProductLabel(products[0]) +
      (products.length > 1 ? " 외 " + (products.length - 1) : "")
    : "전체 유종";
  const showRefresh = data && data.total > 0 && (data.total < 10 || stale);
  return (
    <View style={{ flex: 1, backgroundColor: c.bg }}>
      <View style={{ flex: 1 }}>
        <MapCanvas
          key={mapKey}
          map={map}
          initial={camera}
          retained={retained}
          ranked={ranked}
          rankingProduct={product}
          data={data}
          current={pos}
          type={style}
          region={region}
          products={products}
          onPress={choose}
          onChange={setCamera}
          onError={() => setError(true)}
          selected={station}
        />
        <View
          pointerEvents="box-none"
          style={{
            position: "absolute",
            top: safe.top + 10,
            left: 12,
            right: 12,
            gap: 8,
          }}
        >
          <View style={{ flexDirection: "row", gap: 6, alignItems: "center" }}>
            <View
              style={{
                flex: 1,
                backgroundColor: c.surface,
                borderRadius: 30,
                elevation: 5,
                flexDirection: "row",
                alignItems: "center",
                paddingHorizontal: 12,
              }}
            >
              <Pressable
                accessibilityRole="button"
                accessibilityLabel="지역 이동"
                style={{
                  flex: 1,
                  minHeight: 54,
                  flexDirection: "row",
                  alignItems: "center",
                  gap: 5,
                }}
                onPress={() => setPage("region")}
              >
                <MapPin size={19} color={c.primary} />
                <Text
                  numberOfLines={1}
                  style={{
                    flexShrink: 1,
                    color: region ? c.primary : c.text,
                    fontWeight: "800",
                    fontSize: 16,
                  }}
                >
                  {active?.label || "지역 이동"}
                </Text>
                <ChevronDown color={c.muted} size={16} />
              </Pressable>
              {region && (
                <Pressable
                  accessibilityLabel="지역 해제"
                  hitSlop={6}
                  onPress={() => setRegion(null)}
                >
                  <X color={c.primary} size={18} />
                </Pressable>
              )}
              <Pressable
                accessibilityLabel="유종과 필터"
                accessibilityRole="button"
                onPress={() => setPage("filters")}
                style={{
                  minHeight: 48,
                  flexDirection: "row",
                  alignItems: "center",
                  gap: 6,
                  paddingLeft: 10,
                }}
              >
                <SlidersHorizontal size={17} color={c.primary} />
                <Text style={{ fontWeight: "700", color: c.primary }}>
                  {productName}
                  {count ? " · " + count : ""}
                </Text>
              </Pressable>
            </View>
            <Tool
              label="지도 범위 통계"
              icon={ChartColumn}
              onPress={() => setPage("area")}
            />
          </View>
          <View
            style={{
              flexDirection: "row",
              gap: 6,
              alignItems: "center",
              flexWrap: "wrap",
            }}
          >
            <Pressable
              onPress={() =>
                data &&
                Alert.alert(
                  "가격 정보",
                  data.fuel_prices_last_refreshed_at
                    ? new Date(
                        data.fuel_prices_last_refreshed_at,
                      ).toLocaleString("ko-KR") + " 갱신"
                    : "갱신 시각 미확인",
                )
              }
              style={{
                borderRadius: 20,
                backgroundColor: c.surface,
                paddingHorizontal: 12,
                paddingVertical: 8,
                flexDirection: "row",
                alignItems: "center",
                gap: 6,
                elevation: 3,
              }}
            >
              {query.isFetching ? (
                <ActivityIndicator color={c.primary} size="small" />
              ) : stale ? (
                <ClockAlert color={c.danger} size={16} />
              ) : null}
              <Text
                style={{
                  color: stale ? c.danger : c.text,
                  fontWeight: "700",
                  fontSize: 13,
                }}
              >
                {stale ? "갱신 지연 · " : ""}
                {data?.fuel_statistics?.find((r) => r.product_code === product)
                  ?.average_price
                  ? fuelProductLabel(product) +
                    " 평균 " +
                    Math.round(
                      data.fuel_statistics.find(
                        (r) => r.product_code === product,
                      )!.average_price,
                    ).toLocaleString("ko-KR") +
                    "원"
                  : query.isFetching
                    ? query.failureCount
                      ? "서버 재연결 중"
                      : ranked.length
                        ? "최저가 먼저 표시"
                        : retained?.length
                          ? "이전 가격 · 갱신 중"
                          : "가격 조회 중"
                    : query.isError
                      ? "가격 조회 실패"
                      : data?.total === 0
                        ? "범위 내 주유소 없음"
                        : "가격 정보"}
              </Text>
            </Pressable>
            {showRefresh ? (
              <Tool
                icon={RefreshCw}
                label="범위 가격 갱신"
                onPress={() => {
                  if (filterQuery || data.total >= 10) {
                    toast("필터를 해제하고 9곳 이하로 지도를 좁혀 주세요.");
                    return;
                  }
                  if (!updating.isPending)
                    updating.mutate({
                      viewport: {
                        ...boundsOf(camera),
                        product_codes: products,
                      },
                    });
                }}
              />
            ) : null}
            {updating.isPending && <ActivityIndicator color={c.primary} />}
            {linkProduct && (
              <Action
                label="저장한 유종으로"
                onPress={() => setLinkProduct(null)}
              />
            )}
          </View>
          {error || query.isError ? (
            <Action
              label="지도를 다시 불러오기"
              onPress={() => {
                if (error) {
                  setMapKey((k) => k + 1);
                  setError(false);
                }
                void query.refetch();
              }}
            />
          ) : null}
        </View>
        <View
          style={{
            position: "absolute",
            bottom: 24,
            left: 12,
            flexDirection: "row",
            gap: 8,
          }}
        >
          <Tool
            icon={LocateFixed}
            on={locating}
            label="내 위치"
            onPress={() => {
              if (!locating) void locate();
            }}
          />
          <Tool
            icon={Layers}
            label="지도 종류"
            onPress={() => setPage("style")}
          />
        </View>
        <View style={{ position: "absolute", right: 12, bottom: 38 }}>
          <Tool
            label="전국 유가 통계"
            icon={ChartNoAxesCombined}
            onPress={() => showStats(product)}
          />
        </View>
      </View>
      <Board
        query={ranking}
        pending={query.isFetching}
        failed={query.isError}
        retry={() => void query.refetch()}
        camera={camera}
        product={product}
        products={products}
        filters={filters}
        data={data}
        sorted={prefs.sorted}
        toggle={() => save({ ...prefs, sorted: !prefs.sorted })}
        choose={() => setPage("order")}
        open={open}
        center={center}
        bottom={safe.bottom}
        expanded={expanded}
        fold={() => setExpanded((v) => !v)}
      />
      {page === "filters" && (
        <Filters
          products={products}
          filters={filters}
          onClose={close}
          onChange={(p, f) => {
            if (p === products) save({ ...prefs, filters: f });
            else {
              setLinkProduct(null);
              save({ ...prefs, products: p, filters: f });
            }
          }}
        />
      )}
      {page === "region" && (
        <Regions
          center={camera.center}
          selected={region}
          current={active ?? undefined}
          onSelect={pick}
          onClose={close}
        />
      )}
      {page === "order" && (
        <Sheet title="목록 기준 유종" onClose={close}>
          {choices.map((k) => (
            <Action
              key={k}
              primary={product === k}
              label={fuelProductLabel(k)}
              onPress={() => {
                setOrder(k);
                close();
              }}
            />
          ))}
        </Sheet>
      )}
      {page === "style" && (
        <Sheet title="지도 종류" onClose={close}>
          {(Object.keys(modes) as MapKind[]).map((k) => (
            <Action
              key={k}
              label={modes[k]}
              primary={k === style}
              onPress={() => {
                setStyle(k);
                void storage
                  .setItem("fuel.map", k)
                  .catch(() => toast("지도 설정 저장 실패"));
                close();
              }}
            />
          ))}
        </Sheet>
      )}
      {page === "area" && (
        <ViewportStats
          data={data}
          products={products}
          filterQuery={filterQuery}
          selectedRegion={region}
          onClearRegion={() => setRegion(null)}
          pending={query.isFetching}
          failed={query.isError}
          onRetry={() => void query.refetch()}
          onStats={showStats}
          onClose={close}
        />
      )}
      {page === "stats" && (
        <Statistics
          key={JSON.stringify(stats)}
          initial={stats}
          product={product}
          onClose={close}
          onMap={(code) => {
            setOrder(code);
            setLinkProduct(code);
            close();
          }}
        />
      )}
      {page === "overlap" && (
        <Sheet title="겹친 주유소" onClose={close}>
          {near.map((r) => (
            <Action
              key={r.id}
              label={
                r.name ??
                data?.items.find((p) => p.id === r.id)?.name ??
                "주유소 " + r.id
              }
              onPress={() => open(r)}
            />
          ))}
        </Sheet>
      )}
      {page === "station" && station && (
        <Station
          key={station.id}
          id={station.id}
          coordinate={station.coordinate}
          products={[product, ...products]}
          filterQuery={filterQuery}
          refreshing={updating.isPending}
          onClose={() => {
            setStation(undefined);
            close();
          }}
          onCenter={(lon, lat) => {
            center([lon, lat]);
            close();
          }}
          onRefresh={() => {
            if (!updating.isPending)
              updating.mutate({ station_id: station.id });
          }}
        />
      )}
    </View>
  );
}
