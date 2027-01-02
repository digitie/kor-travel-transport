import {
  Fragment,
  useState,
  useEffect,
  useLayoutEffect,
  useRef,
  useCallback,
  useSyncExternalStore,
  type ReactNode,
  type RefObject,
} from "react";
import {
  View,
  Text,
  Pressable,
  ToastAndroid,
  ActivityIndicator,
  Linking,
  AppState,
  BackHandler,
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
import { usePosition, type Seek } from "./usePosition";
import storage from "@react-native-async-storage/async-storage";
import {
  ChartColumn,
  Layers,
  LocateFixed,
  ChevronDown,
  MapPin,
  RefreshCw,
  SlidersHorizontal,
  Undo2,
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
import { MY_CAR_FUELS } from "@web/lib/my-car";
import { publicFuelPricesStale } from "@web/lib/public-fuel-freshness";
import { displayedRegion } from "@web/lib/fuel-price-distribution";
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
import { CarNotice, CarPage, CarPill, useCar } from "./Car";
import { drop as dropCar, subscribe as onCar, waiting } from "./carLink";
import { MapCanvas, type MapKind } from "./Map";
import { Board, useRanking } from "./Board";
import { Filters, Regions, type Region } from "./Filters";
import { Station } from "./Station";
import { ViewportStats } from "./ViewportStats";
import { Statistics } from "./Statistics";
import {
  closeLayer,
  leaveSpot,
  near,
  openLayer,
  returnToSpot,
  type Layer,
  type Nav,
  type Target,
} from "./navigation";
import {
  defaultCamera,
  visibleRanked,
  retryRead,
  readDelay,
  preferences,
  parseLink,
  placesPath,
  boundsOf,
  type Camera,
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
type Prefs = ReturnType<typeof preferences>;
/** 다른 앱에 다녀오면 로그인을 다시 확인하느라 지도를 내린다. 그동안 보던 자리와 창을 맡아 둔다. */
type Kept = {
  sequence: number;
  camera: Camera;
  nav: Nav;
  region: Region | null;
  linkProduct: string | null;
  order: string;
  expanded: boolean;
  seek: RefObject<Seek | undefined>;
};
export default function App() {
  const auth = useSyncExternalStore(subscribe, snapshot);
  const [saved, setSaved] = useState<Prefs>();
  const [entry, setEntry] = useState<Entry>();
  const kept = useRef<Kept | undefined>(undefined);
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
    if (auth.phase === "guest") {
      kept.current = undefined;
      dropCar();
    }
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
            sequence={entry.sequence}
            kept={kept}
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
  sequence,
  kept,
  persist,
}: {
  sequence: number;
  kept: RefObject<Kept | undefined>;
  saved: Prefs;
  route: ReturnType<typeof parseLink>;
  persist: (p: Prefs) => void;
}) {
  const client = useQueryClient();
  const target = route?.kind === "station" ? route.station : undefined;
  const [restored] = useState(() =>
    kept.current?.sequence === sequence ? kept.current : undefined,
  );
  const [initial] = useState<Camera>(() =>
    restored
      ? restored.camera
      : target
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
  );
  const linked = route && route.kind !== "stats" ? route.product : null;
  const c = useColors(),
    safe = useSafeAreaInsets(),
    map = useRef<VWorldMapHandle>(null);
  const [camera, setCamera] = useState(initial);
  const [prefs, setPrefs] = useState(saved),
    [linkProduct, setLinkProduct] = useState<string | null>(
      restored ? restored.linkProduct : linked,
    );
  const [style, setStyle] = useState<MapKind>("auto"),
    [expanded, setExpanded] = useState(restored?.expanded ?? true);
  const [nav, setNav] = useState<Nav>(
    () =>
      restored?.nav ?? {
        trail: [],
        layers: target
          ? [{ page: "station", station: target }]
          : route?.kind === "stats"
            ? [{ page: "stats", view: route.view }]
            : [],
      },
  );
  const [order, setOrder] = useState(restored?.order ?? linked ?? "B027");
  const [region, setRegion] = useState<Region | null>(restored?.region ?? null),
    [error, setError] = useState(false);
  const [mapKey, setMapKey] = useState(0);
  const [dialog, setDialog] = useState<"price" | "logout">();

  const mine = useCar();
  // 유종을 고른 적이 없으면 내 차의 기름 종류로 시작한다. 저장하지 않으므로 고른 값을 덮지 않는다.
  const carFuel =
    !linkProduct && !prefs.picked ? mine.car?.fuel : undefined;
  const products = linkProduct
      ? [linkProduct]
      : carFuel
        ? [carFuel]
        : prefs.products,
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
  const seek = useRef<Seek | undefined>(
    restored
      ? restored.seek.current
      : !route || route.kind === "map"
        ? {}
        : undefined,
  );
  const [auto] = useState<boolean | "watch">(() =>
    restored && !restored.seek.current
      ? "watch"
      : Boolean(restored) || !route || route.kind === "map",
  );
  const latest = useRef({ camera, nav, region });
  useLayoutEffect(() => {
    latest.current = { camera, nav, region };
    kept.current = {
      sequence,
      camera,
      nav,
      region,
      linkProduct,
      order,
      expanded,
      seek,
    };
  }, [kept, sequence, camera, nav, region, linkProduct, order, expanded]);
  /** 앱이 지도를 옮기기 직전에 부른다. `from`은 고르고 닫히는 메뉴라 돌아와도 다시 열지 않는다. */
  const leave = useCallback((from?: Layer, to?: Target) => {
    const { camera, region } = latest.current;
    setNav((nav) =>
      leaveSpot(from ? closeLayer(nav, from) : nav, camera, region, to),
    );
  }, []);
  /** 고른 지역으로 옮겨 가 멈춘 자리. 옮기는 중이면 null이다. */
  const arrived = useRef<Camera | null>(undefined);
  const moveToFix = useCallback((point?: Coord) => {
    const from = seek.current?.from;
    if (point && from) {
      seek.current = {};
      const { region } = latest.current;
      // 찾는 동안 연 창은 그대로 둔다. 뒤로 가면 창을 닫고 나서 지도가 돌아간다.
      setNav((nav) => ({
        ...leaveSpot(
          { ...nav, layers: [] },
          from,
          region,
          region ? undefined : { center: point, zoom: 14 },
        ),
        layers: nav.layers,
      }));
    }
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
    auto,
    moveToFix,
    seek,
  );
  const center = useCallback(
    (p: Coord) => {
      cancelFollow();
      leave(undefined, { center: p, zoom: 16 });
      map.current?.flyTo({ center: p, zoom: 16, durationMs: 200 });
    },
    [cancelFollow, leave],
  );
  const show = useCallback(
    (layer: Layer) => setNav((nav) => openLayer(nav, layer)),
    [],
  );
  const open = useCallback(
    (item: StationRef) => {
      cancelFollow();
      show({ page: "station", station: item });
    },
    [cancelFollow, show],
  );
  const back = useSyncExternalStore(onCar, waiting);
  const { finish } = mine;
  useEffect(() => {
    if (back)
      void finish().then((shown) => {
        if (shown) show({ page: "car" });
      });
  }, [back, finish, show]);
  // 쓸 수 없는 계정이 되면 내 차의 창도 닫는다.
  const hasCar = Boolean(mine.data);
  useEffect(() => {
    if (!hasCar)
      setNav((nav) => {
        const layer = nav.layers.find(({ page }) => page === "car");
        return layer ? closeLayer(nav, layer) : nav;
      });
  }, [hasCar]);
  const showStats = (code: string) => {
    setOrder(code);
    show({ page: "stats" });
  };
  const goBack = useCallback(() => {
    const back = returnToSpot(latest.current.nav);
    if (!back) return false;
    cancelFollow();
    setNav(back.nav);
    setRegion(back.spot.region);
    map.current?.flyTo({
      center: back.spot.center,
      zoom: back.spot.zoom,
      durationMs: 200,
    });
    return true;
  }, [cancelFollow]);
  // 창은 스스로 뒤로 가기를 받는다. 창이 없으면 앱이 옮긴 지도를 되돌리고, 그것도 없으면 앱을 나간다.
  useEffect(() => {
    const sub = BackHandler.addEventListener("hardwareBackPress", goBack);
    return () => sub.remove();
  }, [goBack]);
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
  function pick(r: Region | null, from: Layer) {
    cancelFollow();
    const again =
      r?.label === region?.label &&
      arrived.current &&
      near(camera, arrived.current);
    if (!again) arrived.current = null;
    if (r) leave(from, again ? camera : undefined);
    else setNav((nav) => closeLayer(nav, from));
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
  }
  function choose(list: StationRef[]) {
    cancelFollow();
    if (list.length === 1) open(list[0]);
    else if (list.length) show({ page: "overlap", near: list });
  }
  const productName = products.length
    ? fuelProductLabel(products[0]) +
      (products.length > 1 ? " 외 " + (products.length - 1) : "")
    : "전체 유종";
  const top = nav.layers.at(-1);
  const selected = top?.page === "station" ? top.station : undefined;
  const showRefresh = data && data.total > 0 && (data.total < 10 || stale);
  /** 아래에 깔린 창도 그대로 두어, 위의 창을 닫으면 보던 자리가 나온다. */
  function sheet(layer: Layer) {
    const close = () => setNav((nav) => closeLayer(nav, layer));
    switch (layer.page) {
      case "filters":
        return (
          <Filters
            products={products}
            filters={filters}
            onClose={close}
            onChange={(p, f) => {
              if (p === products) save({ ...prefs, filters: f });
              else {
                setLinkProduct(null);
                save({ ...prefs, products: p, picked: true, filters: f });
              }
            }}
          />
        );
      case "region":
        return (
          <Regions
            center={camera.center}
            selected={region}
            current={active ?? undefined}
            onSelect={(r) => pick(r, layer)}
            onClose={close}
          />
        );
      case "order":
        return (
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
        );
      case "style":
        return (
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
        );
      case "area":
        return (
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
        );
      case "stats":
        return (
          <Statistics
            initial={layer.view}
            product={product}
            onClose={close}
            onMap={(code) => {
              setOrder(code);
              setLinkProduct(code);
              setNav((nav) => ({ ...nav, layers: [] }));
            }}
          />
        );
      case "car":
        return mine.data ? (
          <CarPage
            mine={mine}
            data={mine.data}
            onFuel={(car) => show({ page: "car-fuel", car })}
            onClose={close}
          />
        ) : null;
      case "car-fuel": {
        const car = mine.data?.cars.find(({ id }) => id === layer.car);
        return car ? (
          <Sheet title="기름 종류" onClose={close}>
            <Rows
              label="기름 종류"
              items={[{ code: null, label: "고르지 않음" }, ...MY_CAR_FUELS].map(
                ({ code, label }) => ({
                  key: code ?? "none",
                  label,
                  checked: car.fuel === code,
                  onPress: () => {
                    if (car.fuel !== code) mine.change(car.id, { fuel: code });
                    close();
                  },
                }),
              )}
            />
          </Sheet>
        ) : null;
      }
      case "overlap":
        return (
          <Sheet title="겹친 주유소" onClose={close}>
            <Rows
              items={layer.near.map((r) => {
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
        );
      case "station": {
        const { station } = layer;
        return (
          <Station
            id={station.id}
            coordinate={station.coordinate}
            products={[product, ...products]}
            filterQuery={filterQuery}
            refreshing={updating.isPending}
            onClose={close}
            onCenter={(lon, lat) => center([lon, lat])}
            onRefresh={() => {
              if (!updating.isPending)
                updating.mutate({ station_id: station.id });
            }}
          />
        );
      }
    }
  }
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
            onNavigate={() => {
              cancelFollow();
              leave();
            }}
            onChange={(camera) => {
              if (arrived.current === null) arrived.current = camera;
              setCamera(camera);
            }}
            onError={() => setError(true)}
            selected={selected}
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
                onPress={() => show({ page: "region" })}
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
                onPress={() => show({ page: "filters" })}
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
            <CarPill mine={mine} onPress={() => show({ page: "car" })} />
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
          pointerEvents="box-none"
          style={{
            position: "absolute",
            bottom: 24,
            left: 12,
            right: 12,
            flexDirection: "row",
            flexWrap: "wrap-reverse",
            gap: 8,
          }}
        >
          <Tool
            icon={LocateFixed}
            on={locating}
            busy={locating}
            label="내 위치"
            onPress={() => {
              seek.current = { from: camera };
              void locate();
            }}
          />
          <Tool
            icon={Layers}
            label="지도 종류"
            onPress={() => show({ page: "style" })}
          />
          <Tool
            label="유가 통계"
            icon={ChartColumn}
            onPress={() => show({ page: "area" })}
          />
          {nav.trail.length > 0 && (
            // 글자가 크거나 화면이 좁으면 윗줄로 올라간다.
            <View style={{ marginLeft: "auto" }}>
              <Action
                floating
                icon={Undo2}
                label="이전 위치로"
                onPress={goBack}
              />
            </View>
          )}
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
        choose={() => show({ page: "order" })}
        open={open}
        center={center}
        bottom={safe.bottom}
        expanded={expanded}
        fold={() => setExpanded((v) => !v)}
        mine={Boolean(carFuel)}
        notice={
          <CarNotice mine={mine} onPress={() => show({ page: "car" })} />
        }
      />
      {nav.layers.map((layer, depth) => (
        <Fragment key={depth + layer.page}>{sheet(layer)}</Fragment>
      ))}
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
    </View>
  );
}
