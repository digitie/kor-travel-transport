import { useEffect, useRef, useState } from "react";
import { ActivityIndicator, Linking, Share, Text, View } from "react-native";
import * as Clipboard from "expo-clipboard";
import {
  BadgeCheck,
  Copy,
  ExternalLink,
  Link,
  MapPin,
  Navigation,
  Phone,
  ReceiptText,
  RefreshCw,
  Share2,
  Smartphone,
} from "lucide-react-native";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { hasCoordinates, hasFuelPrice, type Place } from "@web/lib/journey";
import { fuelChartTime, FUEL_CHART_ORDER } from "@web/lib/fuel-chart-model";
import {
  stationMapLinks,
  stationAppShare,
  stationShareUrl,
} from "@web/lib/fuel-station-links";
import {
  parseSharedStation,
  readSharedStation,
  sharedStationPath,
  SHARED_FUEL_PRODUCTS,
} from "@web/lib/fuel-station-share";
import {
  collectionSourceLabel,
  fuelProductLabel,
} from "@web/lib/transport-presentation";
import {
  loadFuelPriceDistribution,
  signedWon,
} from "@web/lib/fuel-price-distribution";
import { Action, Group, Rows, Sheet, Shortcut, useColors } from "./ui";
import { get } from "./api";
import { History } from "./station/History";
import { Distribution } from "./station/Distribution";
import { gradeFor, phoneUri } from "./station/model";
import { amount, Retry, styles as s } from "./station/common";

type Props = {
  id: number;
  products: string[];
  onClose: () => void;
  onCenter: (lon: number, lat: number) => void;
  onRefresh: () => void;
  refreshing: boolean;
  coordinate?: [number, number];
  filterQuery?: string;
};

export function Station(props: Props) {
  return (
    <Sheet dragBody title="주유소 상세" onClose={props.onClose}>
      <StationReader
        key={[props.id, ...(props.coordinate ?? [])].join("/")}
        {...props}
      />
    </Sheet>
  );
}

function StationReader(props: Props) {
  const { id, coordinate, refreshing } = props;
  const c = useColors();
  const client = useQueryClient();
  const [cached] = useState(() => {
    if (coordinate) return;
    for (const [, payload] of client.getQueriesData<{ items?: Place[] }>({})) {
      const item =
        Array.isArray(payload?.items) &&
        payload.items.find(
          (p) => p?.id === id && p.kind === "fuel_station" && hasCoordinates(p),
        );
      if (item) return item;
    }
  });
  const [lon, lat] = coordinate ?? [cached?.longitude, cached?.latitude];
  const query = useQuery({
    queryKey: ["station", id, "place", lon, lat],
    retry: false,
    queryFn: async ({ signal }) => {
      const request = parseSharedStation(
        new URLSearchParams({
          station: String(id),
          longitude: String(lon),
          latitude: String(lat),
        }),
      );
      if (!request) throw new Error("위치 확인 필요");
      const payload = await get<{ items: Place[] }>(
        sharedStationPath(request),
        signal,
      );
      const { station, stale } = readSharedStation(payload, request);
      if (!station) throw new Error("지점 확인 필요");
      // The share schema strips contact, facility and certification fields.
      return { place: payload.items.find((p) => p.id === id)!, stale };
    },
  });
  const previous = useRef(refreshing);
  useEffect(() => {
    if (previous.current && !refreshing)
      void client.invalidateQueries({ queryKey: ["station", id] });
    previous.current = refreshing;
  }, [client, id, refreshing]);
  const place = query.data?.place ?? cached;
  return (
    <View style={{ gap: 14 }}>
      {query.isFetching && !place && (
        <ActivityIndicator
          color={c.primary}
          accessibilityLabel="주유소 조회 중"
        />
      )}
      {query.error && (
        <Retry
          key={query.errorUpdatedAt}
          label="주유소"
          error={query.error}
          retry={() => void query.refetch()}
        />
      )}
      {place && <Details {...props} place={place} stale={query.data?.stale} />}
    </View>
  );
}

function Details({
  place,
  stale,
  products,
  filterQuery,
  refreshing,
  onRefresh,
  onCenter,
}: Props & { place: Place; stale?: boolean | null }) {
  const c = useColors();
  const prices = (place.prices ?? []).filter(hasFuelPrice);
  const sold = FUEL_CHART_ORDER.filter((code) =>
    prices.some((p) => p.product_code === code),
  );
  const [choice, choose] = useState("");
  const product =
    [choice, ...products].find((code) => sold.includes(code)) ?? sold[0];
  const supported = place.source === "opinet_browser";
  const dist = useQuery({
    queryKey: ["station", place.id, "distribution", product, filterQuery],
    enabled: supported && !!product,
    retry: false,
    queryFn: async ({ signal }) => {
      const data = await loadFuelPriceDistribution(
        get,
        { kind: "station", station_id: place.id },
        product,
        signal,
        filterQuery,
      );
      if (
        data.product_code !== product ||
        (data.station && data.station.station_id !== place.id)
      )
        throw new Error("통계 기준 불일치");
      return data;
    },
  });
  const codes = [
    ...new Set([
      ...SHARED_FUEL_PRODUCTS.map(([code]) => code),
      ...prices.map((p) => p.product_code),
    ]),
  ];
  return (
    <>
      <View style={{ gap: 6 }}>
        <Text style={{ color: c.primary, fontWeight: "700" }}>
          {[place.brand_name, place.station_type].filter(Boolean).join(" · ") ||
            "상표 미제공"}
        </Text>
        <Text
          accessibilityRole="header"
          style={{ color: c.text, fontSize: 26, fontWeight: "800" }}
        >
          {place.name}
        </Text>
        <Text selectable style={{ color: c.muted }}>
          {place.address || "주소 미제공"}
        </Text>
        {place.is_kpetro === true && (
          <View style={s.row}>
            <BadgeCheck color={c.primary} size={20} />
            <Text style={{ color: c.primary }}>오피넷 품질인증 주유소</Text>
          </View>
        )}
        {place.is_electronic === true && (
          <View style={s.row}>
            <ReceiptText color={c.text} size={20} />
            <Text style={{ color: c.text }}>석유 거래상황 전산보고</Text>
          </View>
        )}
      </View>
      <Directions
        place={place}
        product={product ?? products[0]}
        onCenter={onCenter}
      />
      <View style={[s.row, { justifyContent: "space-between" }]}>
        <Text accessibilityRole="header" style={[s.heading, { color: c.text }]}>
          최근 저장 가격
        </Text>
        <Action
          icon={RefreshCw}
          label={refreshing ? "업데이트 중…" : "업데이트"}
          busy={refreshing}
          onPress={onRefresh}
        />
      </View>
      {stale !== false && stale !== undefined && (
        <Text style={{ color: stale ? c.danger : c.muted }}>
          {stale
            ? "가격 갱신이 지연되고 있습니다. 관측 시각을 확인하세요."
            : "가격 갱신 상태 미제공"}
        </Text>
      )}
      <View style={s.row}>
        {codes.map((code) => {
          const row = prices.find((p) => p.product_code === code);
          const grade = row?.price
            ? gradeFor(dist.data, place.id, code, row.price)
            : undefined;
          const old =
            row && Date.now() - Date.parse(row.observed_at) > 7 * 86400000;
          return (
            <View
              key={code}
              style={{
                flexBasis: 135,
                alignSelf: "stretch",
                flexGrow: 1,
                padding: 13,
                gap: 4,
                borderRadius: 20,
                backgroundColor: code === product ? c.tint : c.soft,
              }}
            >
              <Text style={{ color: c.muted }}>{fuelProductLabel(code)}</Text>
              <Text
                style={{
                  fontSize: row ? 22 : 16,
                  fontWeight: row ? "800" : "600",
                  fontVariant: ["tabular-nums"],
                  color: row ? c.text : c.muted,
                }}
              >
                {row?.price ? amount(row.price) + "/L" : "미제공"}
              </Text>
              {grade && (
                <Text style={{ color: c.primary, fontWeight: "700" }}>
                  {grade.grade
                    ? [
                        grade.grade,
                        grade.grade_label,
                        signedWon(grade.difference),
                      ].join(" ")
                    : "비교 부족"}
                </Text>
              )}
              {row && (
                <Text style={{ fontSize: 12, color: c.muted }}>
                  관측 {fuelChartTime(row.observed_at).slice(5)}
                </Text>
              )}
              {old && <Text style={{ color: c.danger }}>7일 이전 관측</Text>}
            </View>
          );
        })}
      </View>
      <Text style={[s.note, { color: c.muted }]}>
        등급은 같은 시군구 기준입니다. 실제 판매가는 주유소에서 확인하세요.
      </Text>
      {supported && !!product && (
        <View style={[s.card, { backgroundColor: c.soft }]}>
          <Text
            accessibilityRole="header"
            style={[s.heading, { color: c.text }]}
          >
            주변 대비 가격
          </Text>
          <Group
            label="비교할 유종"
            value={product}
            options={sold.map((code) => ({
              value: code,
              label: fuelProductLabel(code),
            }))}
            onPick={choose}
          />
          {dist.isPending && <ActivityIndicator color={c.primary} />}
          {dist.error && (
            <Retry
              key={dist.errorUpdatedAt}
              label="가격 분포"
              error={dist.error}
              retry={() => void dist.refetch()}
            />
          )}
          {dist.data && <Distribution data={dist.data} />}
        </View>
      )}
      {supported ? (
        <History id={place.id} />
      ) : (
        <Text style={{ color: c.muted }}>
          이 출처는 가격 추이를 제공하지 않습니다.
        </Text>
      )}
      <View style={[s.card, { backgroundColor: c.soft }]}>
        <Text accessibilityRole="header" style={[s.heading, { color: c.text }]}>
          주유소 정보
        </Text>
        {!!place.facilities?.length && (
          <Text style={{ color: c.text }}>
            편의시설 · {place.facilities.join(" · ")}
          </Text>
        )}
        <Text style={{ color: c.muted }}>
          {collectionSourceLabel(place.source)} · 기준정보 반영{" "}
          {fuelChartTime(place.updated_at)}
        </Text>
        {prices.map((p) => {
          const collected = (p as { collected_at?: string }).collected_at;
          return (
            <Text key={p.product_code} style={[s.note, { color: c.muted }]}>
              {fuelProductLabel(p.product_code)} · 수집{" "}
              {fuelChartTime(collected || p.observed_at)}
              {p.provider_updated_at
                ? "\n제공기관 공시 " + fuelChartTime(p.provider_updated_at)
                : ""}
            </Text>
          );
        })}
      </View>
    </>
  );
}

function Directions({
  place,
  product,
  onCenter,
}: {
  place: Place;
  product?: string;
  onCenter: Props["onCenter"];
}) {
  const c = useColors();
  const [panel, setPanel] = useState("");
  const [notice, tell] = useState("");
  const address = place.address?.trim() || "";
  const tel = phoneUri(place.phone ?? "");
  const target = { ...place, station_key: String(place.id) };
  const url = stationShareUrl(target, product || "B027");
  const hyundai = stationAppShare(place);
  async function open(link: string, fallback?: string) {
    tell("");
    try {
      await Linking.openURL(link);
    } catch {
      if (fallback) {
        try {
          await Linking.openURL(fallback);
          return;
        } catch {}
      }
      tell("앱을 열 수 없습니다. 주소나 전화번호를 길게 눌러 복사하세요.");
    }
  }
  async function copy(text: string) {
    try {
      if (await Clipboard.setStringAsync(text)) {
        tell("복사했습니다.");
        return;
      }
    } catch {}
    tell("텍스트를 길게 눌러 복사하세요.");
  }
  async function share(message: string) {
    tell("");
    try {
      await Share.share({ title: place.name, message });
    } catch {
      tell("공유창을 열 수 없습니다. 복사를 이용하세요.");
    }
  }
  const hyundaiRow = {
    key: "hyundai",
    label: "마이현대로 위치 공유",
    note: "공유창에서 마이현대를 선택하세요. 목록에 없으면 주소를 복사해 앱 지도에서 검색하세요.",
    icon: Smartphone,
    onPress: () =>
      void share([hyundai.text, hyundai.url].filter(Boolean).join("\n")),
  };
  return (
    <View style={{ gap: 10 }}>
      <View style={s.row}>
        <Shortcut
          primary
          icon={Navigation}
          label="길찾기"
          expanded={panel === "route"}
          onPress={() => setPanel(panel === "route" ? "" : "route")}
        />
        {!!place.phone && !!tel && (
          <Shortcut
            icon={Phone}
            label="전화"
            hint={"전화 " + place.phone}
            onPress={() => void open(tel)}
          />
        )}
        <Shortcut
          icon={Share2}
          label="공유"
          expanded={panel === "share"}
          onPress={() => setPanel(panel === "share" ? "" : "share")}
        />
        {hasCoordinates(place) && (
          <Shortcut
            icon={MapPin}
            label="지도"
            hint="지도에서 보기"
            onPress={() => onCenter(place.longitude!, place.latitude!)}
          />
        )}
      </View>
      {!!place.phone && (
        <Text selectable style={{ color: c.muted }}>
          전화번호 {place.phone}
        </Text>
      )}
      {panel === "route" && (
        <Rows
          items={[
            ...stationMapLinks(place)
              .filter((link) => link.label !== "Apple 지도")
              .map((link) => ({
                key: link.label,
                label: link.label,
                icon: Navigation,
                trailing: ExternalLink,
                onPress: () => void open(link.url, link.fallback),
              })),
            hyundaiRow,
          ]}
        />
      )}
      {panel === "share" && (
        <>
          <Rows
            items={[
              {
                key: "address-share",
                label: "주소 공유",
                icon: Share2,
                disabled: !address,
                onPress: () => void share(address),
              },
              {
                key: "address-copy",
                label: "주소 복사",
                icon: Copy,
                disabled: !address,
                onPress: () => void copy(address),
              },
              ...(url
                ? [
                    {
                      key: "link-share",
                      label: "다른 앱으로 공유",
                      note: "이름, 주소, 링크를 함께 보냅니다.",
                      icon: Share2,
                      onPress: () =>
                        void share(
                          [place.name, address, url].filter(Boolean).join("\n"),
                        ),
                    },
                    {
                      key: "link-copy",
                      label: "링크 복사",
                      icon: Link,
                      onPress: () => void copy(url),
                    },
                  ]
                : []),
              hyundaiRow,
            ]}
          />
          {!!url && (
            <Text selectable style={[s.note, { color: c.muted }]}>
              {url}
            </Text>
          )}
        </>
      )}
      {!!notice && (
        <Text accessibilityLiveRegion="polite" style={{ color: c.primary }}>
          {notice}
        </Text>
      )}
    </View>
  );
}
