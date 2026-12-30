import {
  useState,
  useEffect,
  useRef,
  useCallback,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import {
  View,
  Text,
  Pressable,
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
  useQueryClient,
  focusManager,
} from "@tanstack/react-query";
import { StatusBar } from "expo-status-bar";
import { usePosition } from "./usePosition";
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
  Fuel,
  Grid3x3,
  LogOut,
  Map as MapIcon,
  Moon,
  Satellite,
  Smartphone,
  Contrast,
  ChevronRight,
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
import { useColors, Action, Dialog, Rows, Sheet, Tool } from "./ui";
import { get, refresh } from "./api";
import { Login } from "./Login";
import { listenForLinks, type Entry } from "./links";
import {
  lockSession,
  signOut,
  snapshot,
  subscribe,
  verifySession,
} from "./auth";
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
function SessionQueries({ children }: { children: ReactNode }) {
  const [client] = useState(
    () =>
      new QueryClient({
        defaultOptions: { queries: { retry: 1, staleTime: 30000 } },
      }),
  );
  useEffect(() => () => client.clear(), [client]);
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}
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
const modeIcons = {
  auto: Smartphone,
  base: MapIcon,
  midnight: Moon,
  gray: Contrast,
  satellite: Satellite,
  hybrid: Grid3x3,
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
  const auth = useSyncExternalStore(subscribe, snapshot);
  const [saved, setSaved] = useState<Prefs>();
  const [entry, setEntry] = useState<Entry>();
  useEffect(() => listenForLinks(Linking, setEntry, toast), []);
  useEffect(() => {
    storage
      .getItem(prefKey)
      .then((v) => setSaved(preferences(v)))
      .catch(() => setSaved(preferences(null)));
    const update = (state: string) => {
      if (state === "active") void verifySession();
      else if (state === "background") lockSession();
      focusManager.setFocused(
        state === "active" && snapshot().phase === "ready",
      );
    };
    const sub = AppState.addEventListener("change", update);
    update(AppState.currentState ?? "active");
    return () => sub.remove();
  }, []);
  useEffect(() => {
    if (auth.phase === "ready") {
      if (AppState.currentState === "background") lockSession();
      else focusManager.setFocused(true);
    }
  }, [auth]);
  return (
    <SafeAreaProvider>
      <StatusBar style="auto" />
      {auth.phase !== "ready" ? (
        <Login {...auth} />
      ) : saved && entry ? (
        <SessionQueries>
          <Home
            key={entry.sequence}
            route={entry.route}
            saved={saved}
            persist={setSaved}
          />
        </SessionQueries>
      ) : (
        <ActivityIndicator />
      )}
    </SafeAreaProvider>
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
  const client = useQueryClient();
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
  const [camera, setCamera] = useState(initial);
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
    [error, setError] = useState(false);
  const [mapKey, setMapKey] = useState(0);
  const [dialog, setDialog] = useState<"price" | "logout">();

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
    onError: (e) => {
      if (snapshot().phase === "ready") toast(e.message);
    },
  });
  const moveToFix = useCallback((point?: Coord) => {
    if (!point) {
      setCamera(defaultCamera);
      setMapKey((k) => k + 1);
      return;
    }
    const [x, y] = point;
    setRegion(null);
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
  }, []);
  const { pos, locate, locating, cancelFollow } = usePosition(
    !route || route.kind === "map",
    moveToFix,
  );
  const center = useCallback(
    (p: Coord) => {
      cancelFollow();
      map.current?.flyTo({ center: p, zoom: 16, durationMs: 200 });
    },
    [cancelFollow],
  );
  const open = useCallback(
    (item: StationRef) => {
      cancelFollow();
      setStation(item);
      setPage("station");
    },
    [cancelFollow],
  );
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
  function pick(r: Region | null) {
    cancelFollow();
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
    cancelFollow();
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
        <View style={{ flex: 1 }} onTouchMove={cancelFollow}>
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
            onNavigate={cancelFollow}
            onChange={setCamera}
            onError={() => setError(true)}
            selected={station}
          />
        </View>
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
                paddingRight: 4,
              }}
            >
              <Pressable
                accessibilityRole="button"
                accessibilityLabel={
                  active?.label ? "지역 이동, " + active.label : "지역 이동"
                }
                style={({ pressed }) => ({
                  flex: 1,
                  minHeight: 56,
                  flexDirection: "row",
                  alignItems: "center",
                  gap: 6,
                  paddingLeft: 16,
                  borderRadius: 28,
                  backgroundColor: pressed ? c.pressed : "transparent",
                })}
                onPress={() => setPage("region")}
              >
                {!region && <MapPin size={19} color={c.primary} />}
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
                {!region && <ChevronDown color={c.muted} size={16} />}
              </Pressable>
              {region && (
                <Tool
                  flat
                  icon={X}
                  label="지역 해제"
                  onPress={() => setRegion(null)}
                />
              )}
              <Pressable
                accessibilityLabel={
                  "유종과 필터, " +
                  productName +
                  (count ? ", 필터 " + count + "개" : "")
                }
                accessibilityRole="button"
                onPress={() => setPage("filters")}
                style={({ pressed }) => ({
                  minHeight: 48,
                  maxWidth: region ? "42%" : "52%",
                  flexDirection: "row",
                  alignItems: "center",
                  gap: 6,
                  paddingHorizontal: 14,
                  borderRadius: pressed ? 14 : 24,
                  backgroundColor: pressed
                    ? c.pressed
                    : count
                      ? c.tint
                      : c.tonal,
                })}
              >
                <SlidersHorizontal
                  size={18}
                  color={count ? c.onTint : c.text}
                />
                <Text
                  numberOfLines={1}
                  style={{
                    flexShrink: 1,
                    fontWeight: "700",
                    color: count ? c.onTint : c.text,
                  }}
                >
                  {productName}
                  {count ? " · " + count : ""}
                </Text>
              </Pressable>
            </View>
            <Tool
              icon={LogOut}
              label="로그아웃"
              onPress={() => setDialog("logout")}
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
              accessibilityRole="button"
              accessibilityHint="가격 갱신 시각을 봅니다."
              onPress={() => data && setDialog("price")}
              style={({ pressed }) => ({
                minHeight: 48,
                borderRadius: pressed ? 14 : 24,
                backgroundColor: pressed ? c.pressed : c.surface,
                paddingHorizontal: 14,
                paddingVertical: 8,
                flexDirection: "row",
                alignItems: "center",
                gap: 6,
                elevation: 3,
              })}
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
                  fontSize: 14,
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
            busy={locating}
            label="내 위치"
            onPress={() => {
              void locate();
            }}
          />
          <Tool
            icon={Layers}
            label="지도 종류"
            onPress={() => setPage("style")}
          />
          <Tool
            label="지도 범위 통계"
            icon={ChartColumn}
            onPress={() => setPage("area")}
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
          <Rows
            label="목록 기준 유종"
            items={choices.map((k) => ({
              key: k,
              label: fuelProductLabel(k),
              checked: product === k,
              onPress: () => {
                setOrder(k);
                close();
              },
            }))}
          />
        </Sheet>
      )}
      {page === "style" && (
        <Sheet title="지도 종류" onClose={close}>
          <Rows
            label="지도 종류"
            items={(Object.keys(modes) as MapKind[]).map((k) => ({
              key: k,
              label: modes[k],
              icon: modeIcons[k],
              checked: k === style,
              onPress: () => {
                setStyle(k);
                void storage
                  .setItem("fuel.map", k)
                  .catch(() => toast("지도 설정 저장 실패"));
                close();
              },
            }))}
          />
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
          <Rows
            items={near.map((r) => {
              const item = data?.items.find((p) => p.id === r.id);
              const price = item?.prices.find(
                (x) => x.product_code === product,
              )?.price;
              return {
                key: String(r.id),
                label: r.name ?? item?.name ?? "주유소 " + r.id,
                note: price
                  ? fuelProductLabel(product) +
                    " " +
                    price.toLocaleString("ko-KR") +
                    "원"
                  : undefined,
                icon: Fuel,
                trailing: ChevronRight,
                onPress: () => open(r),
              };
            })}
          />
        </Sheet>
      )}
      {dialog === "price" && (
        <Dialog
          title="가격 정보"
          message={
            data?.fuel_prices_last_refreshed_at
              ? new Date(data.fuel_prices_last_refreshed_at).toLocaleString(
                  "ko-KR",
                ) + " 갱신"
              : "갱신 시각 미확인"
          }
          onClose={() => setDialog(undefined)}
        />
      )}
      {dialog === "logout" && (
        <Dialog
          title="로그아웃"
          message="유가 지도에서 로그아웃할까요?"
          confirm="로그아웃"
          onConfirm={() => void signOut()}
          onClose={() => setDialog(undefined)}
        />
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
