import { useEffect, useMemo, useState } from "react";
import { AppState, ToastAndroid, View } from "react-native";
import * as Clipboard from "expo-clipboard";
import {
  ALL_ROUTES,
  HIGHWAY_PRODUCTS,
  PUBLIC_FUEL_AREAS,
  PUBLIC_FUEL_PRODUCTS,
  currentScope,
  displayRegionLabel,
  fitProductToArea,
  kstDay,
  listScope,
  parseStatisticsView,
  regionOptions,
  regionSubstitution,
  resolveRegion,
  sidoOfSigungu,
  sigunguGroups,
  statisticsPath,
  statisticsViewQuery,
  type PublicFuelMetrics,
  type PublicFuelStatisticsView,
  type RegionOption,
} from "@web/lib/public-fuel-statistics";
import { fuelProductLabel } from "@web/lib/transport-presentation";
import { Copy, Map as MapIcon } from "lucide-react-native";
import { Action, Chip, Disclosure, Group, Sheet, useColors } from "./ui";
import { Card, Note, Status, origin, styles, useCurrent } from "./stats/common";
import { Current } from "./stats/Current";
import { Trend } from "./stats/Trend";

function Picker({
  title,
  options,
  value,
  onPick,
}: {
  title: string;
  options: RegionOption[];
  value: string;
  onPick: (key: string) => void;
}) {
  const c = useColors();
  const [open, setOpen] = useState(false);
  const label = options.find((o) => o.key === value)?.label;
  return (
    <View style={{ gap: 6 }}>
      <Disclosure
        label={title + " · " + (label || "선택")}
        open={open}
        onPress={() => setOpen(!open)}
      />
      {open && (
        <View
          accessibilityRole="radiogroup"
          accessibilityLabel={title}
          style={[
            styles.row,
            { backgroundColor: c.soft, borderRadius: 18, padding: 10 },
          ]}
        >
          {options.map((o) => (
            <Chip
              single
              key={o.key}
              label={o.label}
              selected={value === o.key}
              onPress={() => {
                setOpen(false);
                onPick(o.key);
              }}
            />
          ))}
        </View>
      )}
    </View>
  );
}

function Regions({
  items,
  view,
  pick,
}: {
  items: PublicFuelMetrics[];
  view: PublicFuelStatisticsView;
  pick: (key: string) => void;
}) {
  const { area, region } = view;
  const groups = useMemo(
    () => (area === "sigungu" ? sigunguGroups(items) : []),
    [items, area],
  );
  if (area === "sigungu") {
    const group = groups.find((g) => g.sido === sidoOfSigungu(region));
    return (
      <>
        <Picker
          title="시도"
          value={group?.sido ?? ""}
          options={groups.map((g) => ({ key: g.sido, label: g.label }))}
          onPick={(key) =>
            pick(groups.find((g) => g.sido === key)?.sigungu[0]?.key ?? "")
          }
        />
        {group && (
          <Picker
            key={group.sido}
            title="시군구"
            value={region}
            options={group.sigungu}
            onPick={pick}
          />
        )}
      </>
    );
  }
  const options = regionOptions(items);
  if (area === "highway")
    options.unshift({ key: ALL_ROUTES, label: "전체 노선" });
  return (
    <Picker
      title={area === "highway" ? "노선" : "시도"}
      options={options}
      value={region || ALL_ROUTES}
      onPick={pick}
    />
  );
}

export function Statistics({
  product,
  onClose,
  onMap,
  initial,
}: {
  product: string;
  onClose: () => void;
  onMap: (product: string) => void;
  initial?: PublicFuelStatisticsView;
}) {
  const [state, setState] = useState(() =>
    fitProductToArea(initial ?? parseStatisticsView({}, product)),
  );
  const [prior, setPrior] = useState<string | null>(null);
  const { view, replaced } = state;
  const { area } = view;
  const highway = area === "highway";
  const wantsAll = currentScope(view) === "highways";
  const path = statisticsPath("highways", view.product);
  const routes = useCurrent(wantsAll ? path : null);
  const list = useCurrent(
    wantsAll && routes.isPending
      ? null
      : statisticsPath(listScope(area), view.product),
  );
  const items = list.data?.items;
  const region = useMemo(
    () => (items ? resolveRegion(view, items) : view.region),
    [view, items],
  );
  const resolved = { ...view, region };
  const scope = currentScope(resolved);
  const fallback = useCurrent(!wantsAll && scope === "highways" ? path : null);
  const current = scope === "highways" ? (wantsAll ? routes : fallback) : list;
  const { dataUpdatedAt, refetch } = current;
  useEffect(() => {
    const subscription = AppState.addEventListener("change", (status) => {
      if (
        status === "active" &&
        dataUpdatedAt &&
        Date.now() - dataUpdatedAt > 600000
      )
        void refetch();
    });
    return () => subscription.remove();
  }, [dataUpdatedAt, refetch]);
  const data = current.data;
  const item =
    scope === "highways" || area === "nationwide"
      ? data?.items[0]
      : data?.items.find((x) => x.scope_key === region);
  const name = fuelProductLabel(view.product);
  const label = item ? displayRegionLabel(item.label) + " · " + name : name;
  const to = kstDay(data?.generated_at);
  const substitution = regionSubstitution(view, region, prior);
  function update(patch: Partial<PublicFuelStatisticsView>) {
    if (patch.period) {
      setState({ ...state, view: { ...view, ...patch } });
      return;
    }
    setPrior(item?.label ?? null);
    setState(fitProductToArea({ ...resolved, ...patch }));
  }
  async function copy() {
    const url =
      origin +
      "/statistics?" +
      statisticsViewQuery(resolved, { keepProduct: true });
    try {
      if (await Clipboard.setStringAsync(url)) {
        ToastAndroid.show("통계 링크를 복사했습니다.", ToastAndroid.LONG);
        return;
      }
    } catch {}
    ToastAndroid.show("링크를 복사할 수 없습니다.", ToastAndroid.LONG);
  }
  return (
    <Sheet title="지역별 유가 통계" onClose={onClose}>
      <View style={{ gap: 14, paddingBottom: 18 }}>
        <Group
          label="지역 단위"
          value={area}
          options={PUBLIC_FUEL_AREAS.map(([value, label]) => ({
            value,
            label,
          }))}
          onPick={(key) =>
            update({
              area: key as PublicFuelStatisticsView["area"],
              region: "",
            })
          }
        />
        {area !== "nationwide" && (
          <>
            {scope === "highways" && !(wantsAll && routes.isPending) && (
              <Status query={list} what="노선 목록" />
            )}
            {(highway || !!items?.length) && (
              <Regions
                key={area}
                view={resolved}
                items={items ?? []}
                pick={(key) => update({ region: key })}
              />
            )}
          </>
        )}
        <Group
          label="유종"
          value={view.product}
          options={PUBLIC_FUEL_PRODUCTS.map((code) => ({
            value: code,
            label: fuelProductLabel(code),
            disabled: highway && !HIGHWAY_PRODUCTS.includes(code),
          }))}
          onPick={(product) => update({ product })}
        />
        {highway && (
          <Note>고속도로 휴게소는 휘발유·경유·LPG 가격만 제공합니다.</Note>
        )}
        {replaced && (
          <Note warning>
            {fuelProductLabel(replaced)} 가격이 없어 {name}로 변경했습니다.
          </Note>
        )}
        {substitution && item && (
          <Note warning>
            {substitution.name ?? "선택한 지역"}의 {name} 통계가 없어{" "}
            {displayRegionLabel(item.label)} 값을 표시합니다.
          </Note>
        )}
        <Card title={label + " 현재 가격"}>
          <Status query={current} what="현재 통계" />
          {data &&
            (!data.generated_at ? (
              <Note>
                아직 공개된 통계가 없습니다. 첫 수집 후 다시 확인해 주세요.
              </Note>
            ) : !item ? (
              <Note>
                이 범위에는 {name} 통계가 없습니다. 다른 지역이나 유종을
                선택하세요.
              </Note>
            ) : (
              <Current
                item={item}
                product={view.product}
                scope={scope}
                pending={data.update_pending}
                generated={data.generated_at}
              />
            ))}
        </Card>
        {item && to && !list.isPending && (
          <Trend
            view={resolved}
            scope={scope}
            region={item.scope_key}
            to={to}
            label={label}
            onPeriod={(period) => update({ period })}
          />
        )}
        <View style={styles.row}>
          <Action icon={Copy} label="통계 링크 복사" onPress={copy} />
          <Action
            primary
            icon={MapIcon}
            label={name + " 지도"}
            onPress={() => onMap(view.product)}
          />
        </View>
        <Note>
          전국·시도·시군구는 오피넷, 고속도로 휴게소는 한국도로공사 자료입니다.
          평균은 각 판매처의 가격을 한 번씩 반영하며 할인·적립은 제외하지
          않습니다.
        </Note>
        <Note>
          하루 값은 그날 마지막으로 수집한 가격입니다. 기록이 없는 날은 선을
          끊고 다른 가격으로 채우지 않습니다.
        </Note>
      </View>
    </Sheet>
  );
}
