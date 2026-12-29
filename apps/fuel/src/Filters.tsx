import { type ComponentRef, useRef, useState } from "react";
import {
  ActivityIndicator,
  Image,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
  useWindowDimensions,
} from "react-native";
import { Check, MapPin } from "lucide-react-native";
import { useQuery } from "@tanstack/react-query";
import { FUEL_CHART_ORDER } from "@web/lib/fuel-chart-model";
import { fuelProductLabel } from "@web/lib/transport-presentation";
import {
  activeFilterCount,
  BRAND_FILTERS,
  brandRelevant,
  DEFAULT_PUBLIC_FUEL_FILTERS,
  FLAG_FILTERS,
  isBrandChecked,
  NEAR_MIN_STEPS,
  toggleBrand,
  type PublicFuelFilters,
} from "@web/lib/public-fuel-filters";
import {
  fuelRegionDefault,
  type FuelRegionDefault,
} from "@web/lib/public-fuel-region";
import { Action, Chip, Sheet, useColors } from "./ui";
import { get } from "./api";
import {
  parseCatalog,
  toggleProduct,
  toRegion,
  type AreaChoice,
  type Region,
} from "./filters/model";

export type { AreaChoice, Region } from "./filters/model";

const logos: Record<string, number | undefined> = {
  SKE: require("../../../packages/kor-travel-transport-admin/frontend/public/fuel-brands/sk.gif"),
  GSC: require("../../../packages/kor-travel-transport-admin/frontend/public/fuel-brands/gs.gif"),
  HDO: require("../../../packages/kor-travel-transport-admin/frontend/public/fuel-brands/hy.gif"),
  SOL: require("../../../packages/kor-travel-transport-admin/frontend/public/fuel-brands/soil.gif"),
  RTO: require("../../../packages/kor-travel-transport-admin/frontend/public/fuel-brands/rto.gif"),
  NHO: require("../../../packages/kor-travel-transport-admin/frontend/public/fuel-brands/nho.gif"),
  RTX: require("../../../packages/kor-travel-transport-admin/frontend/public/fuel-brands/rtx.gif"),
  NCO: require("../../../packages/kor-travel-transport-admin/frontend/public/fuel-brands/nc.gif"),
  SKG: require("../../../packages/kor-travel-transport-admin/frontend/public/fuel-brands/sk_gas.gif"),
  E1G: require("../../../packages/kor-travel-transport-admin/frontend/public/fuel-brands/e1.gif"),
};

function Heading({ children }: { children: string }) {
  const c = useColors();
  return (
    <Text
      accessibilityRole="header"
      style={[styles.heading, { color: c.text }]}
    >
      {children}
    </Text>
  );
}

export function Filters({
  products,
  filters,
  onChange,
  onClose,
}: {
  products: string[];
  filters: PublicFuelFilters;
  onChange: (p: string[], f: PublicFuelFilters) => void;
  onClose: () => void;
}) {
  const c = useColors();
  const single = products.length === 1;
  const dirty =
    products.length > 0 ||
    activeFilterCount(filters) > 0 ||
    filters.brands.length > 0;
  const update = (patch: Partial<PublicFuelFilters>) =>
    onChange(products, { ...filters, ...patch });

  return (
    <Sheet title="유종·필터" onClose={onClose}>
      <View style={styles.section}>
        <Heading>유종</Heading>
        <View style={styles.wrap}>
          <Chip
            label="전체 유종"
            selected={!products.length}
            onPress={() => onChange([], filters)}
          />
          {FUEL_CHART_ORDER.map((code) => (
            <Chip
              key={code}
              label={fuelProductLabel(code)}
              selected={products.includes(code)}
              onPress={() =>
                onChange(
                  toggleProduct(FUEL_CHART_ORDER, products, code),
                  filters,
                )
              }
            />
          ))}
        </View>
      </View>

      <View style={[styles.card, { backgroundColor: c.soft }]}>
        <Heading>지도 최저가</Heading>
        <Text style={{ color: c.muted }}>
          {single
            ? "현재 지도 최저가에 선택한 금액을 더한 가격까지 표시합니다."
            : "유종을 하나만 선택하면 가격 범위를 정할 수 있어요."}
        </Text>
        {single && (
          <View style={styles.wrap}>
            <Chip
              label="전체"
              selected={filters.near_min == null}
              onPress={() => update({ near_min: null })}
            />
            {NEAR_MIN_STEPS.map((step) => (
              <Chip
                key={step}
                label={`+${step}원`}
                selected={filters.near_min === step}
                onPress={() => update({ near_min: step })}
              />
            ))}
          </View>
        )}
      </View>

      <View style={styles.section}>
        <Heading>주유소 조건</Heading>
        <View style={styles.wrap}>
          {FLAG_FILTERS.map(({ key, label }) => (
            <Chip
              key={key}
              label={label.replace(/'/g, "").replace(/ 만$/, "")}
              selected={filters[key]}
              onPress={() => update({ [key]: !filters[key] })}
            />
          ))}
        </View>
      </View>

      <View style={styles.section}>
        <Heading>브랜드</Heading>
        <Chip
          label="브랜드 전체 선택"
          selected={!filters.brands.length}
          onPress={() => update({ brands: [] })}
        />
        <View style={[styles.group, { backgroundColor: c.soft }]}>
          {BRAND_FILTERS.map((brand) => {
            const relevant = brandRelevant(brand, products);
            const checked = isBrandChecked(filters, brand.key);
            const next = toggleBrand(filters, brand.key, !checked, products);
            const disabled = !relevant || next === filters;
            const logo = logos[brand.icon];
            return (
              <Pressable
                key={brand.key}
                disabled={disabled}
                accessibilityRole="checkbox"
                accessibilityState={{ disabled, checked }}
                onPress={() => onChange(products, next)}
                style={({ pressed }) => [
                  styles.row,
                  { backgroundColor: pressed ? c.tint : c.soft },
                ]}
              >
                <View
                  style={[
                    styles.logo,
                    { backgroundColor: logo ? "white" : c.surface },
                  ]}
                >
                  {logo ? (
                    <Image
                      source={logo}
                      resizeMode="contain"
                      style={styles.image}
                    />
                  ) : (
                    <Text style={{ color: c.muted }}>···</Text>
                  )}
                </View>
                <View style={styles.flex}>
                  <Text
                    style={{ color: relevant ? c.text : c.muted, fontSize: 16 }}
                  >
                    {brand.label}
                  </Text>
                  {disabled && (
                    <Text style={{ color: c.muted }}>
                      {relevant
                        ? "브랜드를 하나 이상 선택해야 합니다"
                        : "이 유종 없음 · 적용 안 함"}
                    </Text>
                  )}
                </View>
                <View
                  style={[
                    styles.box,
                    {
                      borderColor: checked ? c.primary : c.muted,
                      backgroundColor: checked ? c.primary : c.surface,
                      opacity: relevant ? 1 : 0.45,
                    },
                  ]}
                >
                  {checked && (
                    <Check size={16} color={c.onPrimary} strokeWidth={3} />
                  )}
                </View>
              </Pressable>
            );
          })}
        </View>
      </View>
      <View style={styles.actions}>
        <Action
          label="초기화"
          disabled={!dirty}
          onPress={() => onChange([], DEFAULT_PUBLIC_FUEL_FILTERS)}
        />
        <Action label="닫기" primary onPress={onClose} />
      </View>
    </Sheet>
  );
}

type Option = { value: string; label: string };

function AreaColumn({
  title,
  options,
  selected,
  onPick,
}: {
  title: string;
  options: Option[];
  selected?: string;
  onPick: (value: string) => void;
}) {
  const c = useColors();
  const scroll = useRef<ComponentRef<typeof ScrollView>>(null);
  const { height } = useWindowDimensions();
  const viewport = Math.max(144, Math.min(336, height * 0.36));
  return (
    <View style={[styles.flex, { gap: 8 }]}>
      <Heading>{title}</Heading>
      <ScrollView
        ref={scroll}
        nestedScrollEnabled
        style={{ height: viewport, backgroundColor: c.soft, borderRadius: 20 }}
        persistentScrollbar
      >
        {options.map(({ value, label }) => {
          const active = value === selected;
          return (
            <Pressable
              key={value}
              accessibilityRole="radio"
              accessibilityState={{ checked: active }}
              onLayout={
                active
                  ? (event) => {
                      const { y, height: rowHeight } = event.nativeEvent.layout;
                      scroll.current?.scrollTo({
                        y: Math.max(0, y - (viewport - rowHeight) / 2),
                        animated: false,
                      });
                    }
                  : undefined
              }
              onPress={() => onPick(value)}
              style={({ pressed }) => [
                styles.row,
                {
                  backgroundColor: active
                    ? c.primary
                    : pressed
                      ? c.tint
                      : c.soft,
                  borderRadius: active ? 18 : 0,
                },
              ]}
            >
              <Text
                style={[
                  styles.flex,
                  {
                    color: active ? c.onPrimary : c.text,
                    fontWeight: active ? "700" : "400",
                    fontSize: 15,
                  },
                ]}
              >
                {label}
              </Text>
              {active && <Check size={18} color={c.onPrimary} />}
            </Pressable>
          );
        })}
        {!options.length && (
          <Text style={{ padding: 12, color: c.muted }}>
            선택 가능한 지역이 없습니다.
          </Text>
        )}
      </ScrollView>
    </View>
  );
}

export function Regions({
  center,
  selected,
  current,
  onSelect,
  onClose,
}: {
  center: [number, number];
  selected: Region | null;
  current?: AreaChoice;
  onSelect: (r: Region | null) => void;
  onClose: () => void;
}) {
  const c = useColors();
  const [picked, setPicked] = useState<FuelRegionDefault>();
  const { data, isPending, refetch } = useQuery({
    queryKey: ["fuel", "area-catalog"],
    queryFn: async ({ signal }) =>
      parseCatalog(await get<unknown>("fuel/area-catalog", signal)),
    retry: 1,
    staleTime: 300_000,
  });
  const choice = picked ?? fuelRegionDefault(data, selected ?? current, center);
  const province =
    data?.items.find((row) => row.sido_value === choice?.sido_value) ??
    data?.items[0];
  const district = province?.sigungu.find(
    (row) => row.sigungu_value === choice?.sigungu_value,
  );
  const region = province && district ? toRegion(province, district) : null;
  function confirm(value: Region | null) {
    onSelect(value);
    onClose();
  }

  return (
    <Sheet title="지역 이동" onClose={onClose}>
      {data && province ? (
        <>
          <View style={styles.columns}>
            <AreaColumn
              title="시/도"
              selected={province.sido_value}
              options={data.items.map((row) => ({
                value: row.sido_value,
                label: row.sido_name,
              }))}
              onPick={(sido_value) => {
                if (province.sido_value !== sido_value)
                  setPicked({ sido_value });
              }}
            />
            <AreaColumn
              key={province.sido_value}
              title="구/군/시"
              selected={district?.sigungu_value}
              options={province.sigungu.map((row) => ({
                value: row.sigungu_value,
                label: row.sigungu_name,
              }))}
              onPick={(sigungu_value) =>
                setPicked({ sido_value: province.sido_value, sigungu_value })
              }
            />
          </View>
          <View style={styles.row}>
            <MapPin size={20} color={c.primary} />
            <Text
              accessibilityLiveRegion="polite"
              style={[styles.flex, { color: c.text, fontWeight: "600" }]}
            >
              {region?.name ?? "구/군/시를 선택하세요"}
            </Text>
          </View>
        </>
      ) : isPending ? (
        <View style={styles.row}>
          <ActivityIndicator color={c.primary} />
          <Text style={{ color: c.muted }}>지역 목록 불러오는 중…</Text>
        </View>
      ) : (
        <View style={styles.section}>
          <Text accessibilityRole="alert" style={{ color: c.danger }}>
            지역 목록을 불러오지 못했습니다.
          </Text>
          <Action label="다시 시도" onPress={() => void refetch()} />
        </View>
      )}
      <View style={styles.actions}>
        <Action label="취소" onPress={onClose} />
        {selected && <Action label="해제" onPress={() => confirm(null)} />}
        <Action
          primary
          label="이동"
          disabled={!region}
          onPress={() => {
            if (region) confirm(region);
          }}
        />
      </View>
    </Sheet>
  );
}

const styles = StyleSheet.create({
  flex: { flex: 1 },
  section: { gap: 10, marginBottom: 22 },
  card: { gap: 10, marginBottom: 22, padding: 16, borderRadius: 24 },
  heading: { fontSize: 17, fontWeight: "700" },
  wrap: { flexDirection: "row", flexWrap: "wrap", gap: 8 },
  actions: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: 8,
    justifyContent: "flex-end",
  },
  columns: { flexDirection: "row", gap: 10 },
  group: { borderRadius: 22, overflow: "hidden" },
  row: {
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
    minHeight: 52,
    paddingHorizontal: 12,
    paddingVertical: 8,
  },
  logo: {
    width: 36,
    height: 36,
    borderRadius: 12,
    alignItems: "center",
    justifyContent: "center",
  },
  image: { width: 28, height: 28 },
  box: {
    width: 22,
    height: 22,
    borderWidth: 2,
    borderRadius: 7,
    alignItems: "center",
    justifyContent: "center",
  },
});
