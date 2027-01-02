import {
  GestureHandlerRootView,
  GestureDetector,
  Gesture,
} from "react-native-gesture-handler";
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import {
  ActivityIndicator,
  Modal,
  Pressable,
  View,
  Text,
  ScrollView,
  useColorScheme,
  useWindowDimensions,
  Animated,
  type TextProps,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import {
  ArrowLeft,
  Check,
  ChevronDown,
  ChevronUp,
  X,
  type LucideIcon,
} from "lucide-react-native";
import { keepWords } from "./model";

const day = {
  bg: "#f4f8f6",
  surface: "#ffffff",
  soft: "#edf2ef",
  text: "#14241f",
  muted: "#50645c",
  primary: "#006451",
  onPrimary: "#ffffff",
  tint: "#c9f6dc",
  line: "#d9e5de",
  danger: "#b72526",
  warn: "#7c4a00",
  warnTint: "#ffedd2",
  warnPressed: "#fbd9a6",
  ok: "#1b8a4b",
  tonal: "#d5e8dd",
  pressed: "#bcd8c9",
  primaryPressed: "#004d3e",
  onTint: "#00412f",
  outline: "#6f8379",
  disabled: "#e0e7e3",
  scrim: "#001d1766",
  // 유종마다 고정한 그래프 색(휘발유·경유·고급유·LPG·등유)
  series: ["#008a70", "#d0560a", "#2f6fe0", "#c23f9a", "#8f7000"],
};
const night = {
  bg: "#101915",
  surface: "#19251f",
  soft: "#26362e",
  text: "#f0faf5",
  muted: "#bbcec4",
  primary: "#bcf96a",
  onPrimary: "#123906",
  tint: "#265444",
  line: "#394f44",
  danger: "#ffaca6",
  warn: "#ffcf87",
  warnTint: "#4b3512",
  warnPressed: "#614618",
  ok: "#57c98a",
  tonal: "#355043",
  pressed: "#466656",
  primaryPressed: "#a3dc55",
  onTint: "#d8f7e6",
  outline: "#8da398",
  disabled: "#2c3a33",
  scrim: "#000000a6",
  series: ["#1fa884", "#dd6f2a", "#5a8df0", "#d060aa", "#a88a1e"],
};
export const useColors = () => (useColorScheme() === "dark" ? night : day);

/** 눌림은 투명도 대신 색과 모서리로 보인다. */
type Tone = "tonal" | "primary" | "outline" | "text";
/** 안내 문장. 좁은 화면에서 낱말 단위로 줄을 바꾸고, 화면 읽기에는 원문을 준다. */
export function Sentence({
  children,
  ...props
}: Omit<TextProps, "children"> & { children: string }) {
  return (
    <Text accessibilityLabel={children} {...props}>
      {keepWords(children)}
    </Text>
  );
}

export function Action({
  label,
  onPress,
  primary = false,
  outline = false,
  text = false,
  danger = false,
  large = false,
  floating = false,
  disabled = false,
  busy = false,
  icon: Icon,
}: {
  label: string;
  onPress: () => void;
  primary?: boolean;
  /** 색이 있는 카드 안의 보조 동작 */
  outline?: boolean;
  /** 대화 상자의 취소처럼 가장 약한 동작 */
  text?: boolean;
  /** 지우거나 끊는 동작의 글자색 */
  danger?: boolean;
  large?: boolean;
  /** 지도 위에 띄우는 단추 */
  floating?: boolean;
  disabled?: boolean;
  busy?: boolean;
  icon?: LucideIcon;
}) {
  const c = useColors();
  const tone: Tone = primary
    ? "primary"
    : outline
      ? "outline"
      : text
        ? "text"
        : "tonal";
  const off = disabled || busy;
  const ink = disabled
    ? c.muted
    : danger
      ? c.danger
    : { primary: c.onPrimary, tonal: c.text, outline: c.text, text: c.primary }[
        tone
      ];
  const fill = {
    primary: c.primary,
    tonal: floating ? c.surface : c.tonal,
    outline: "transparent",
    text: "transparent",
  }[tone];
  const height = large ? 56 : 48;
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ disabled: off, busy }}
      disabled={off}
      onPress={onPress}
      style={({ pressed }) => ({
        flexDirection: "row",
        gap: 8,
        borderRadius: pressed ? 12 : height / 2,
        elevation: floating ? 3 : 0,
        paddingHorizontal: large ? 24 : 18,
        minHeight: height,
        paddingVertical: 9,
        alignItems: "center",
        justifyContent: "center",
        borderWidth: tone === "outline" ? 1 : 0,
        borderColor: disabled ? c.line : c.outline,
        backgroundColor:
          disabled && tone !== "outline" && tone !== "text"
            ? c.disabled
            : pressed
              ? tone === "primary"
                ? c.primaryPressed
                : c.pressed
              : fill,
      })}
    >
      {busy ? (
        <ActivityIndicator size="small" color={ink} />
      ) : (
        Icon && <Icon size={large ? 22 : 19} color={ink} />
      )}
      <Text
        style={{
          flexShrink: 1,
          textAlign: "center",
          color: ink,
          fontWeight: "700",
          fontSize: large ? 17 : 15,
        }}
      >
        {label}
      </Text>
    </Pressable>
  );
}

/** 켜고 끄는 조건. 선택지가 많아 이어진 단추로 둘 수 없으면 `single`로 하나만 고르게 한다. */
export function Chip({
  label,
  onPress,
  selected = false,
  disabled = false,
  single = false,
}: {
  label: string;
  onPress: () => void;
  selected?: boolean;
  single?: boolean;
  disabled?: boolean;
}) {
  const c = useColors();
  return (
    <Pressable
      accessibilityState={{ checked: selected, disabled }}
      accessibilityRole={single ? "radio" : "checkbox"}
      disabled={disabled}
      onPress={onPress}
      style={{ minHeight: 48, justifyContent: "center" }}
    >
      {({ pressed }) => (
        <View
          style={{
            minHeight: 40,
            flexDirection: "row",
            alignItems: "center",
            gap: 6,
            paddingHorizontal: 14,
            paddingVertical: 8,
            borderWidth: 1,
            borderColor: selected
              ? disabled
                ? c.disabled
                : c.primary
              : disabled
                ? c.line
                : c.outline,
            borderRadius: selected || pressed ? 12 : 20,
            backgroundColor: selected
              ? disabled
                ? c.disabled
                : c.primary
              : pressed
                ? c.pressed
                : "transparent",
          }}
        >
          {selected && !single && (
            <Check
              size={16}
              strokeWidth={3}
              color={disabled ? c.muted : c.onPrimary}
            />
          )}
          <Text
            style={{
              flexShrink: 1,
              color: disabled ? c.muted : selected ? c.onPrimary : c.text,
              fontSize: 14,
              fontWeight: "700",
            }}
          >
            {label}
          </Text>
        </View>
      )}
    </Pressable>
  );
}

export type Option = { value: string; label: string; disabled?: boolean };

/** 짧은 선택지 가운데 하나를 고르는 이어진 단추. 글자가 커지면 줄을 바꾼다. */
export function Group({
  label,
  options,
  value,
  onPick,
}: {
  label: string;
  options: Option[];
  value: string;
  onPick: (value: string) => void;
}) {
  const c = useColors();
  return (
    <View
      accessibilityRole="radiogroup"
      accessibilityLabel={label}
      style={{ flexDirection: "row", flexWrap: "wrap", gap: 2 }}
    >
      {options.map((option, i) => {
        const active = option.value === value;
        const left = i === 0 ? 24 : 8;
        const right = i === options.length - 1 ? 24 : 8;
        return (
          <Pressable
            key={option.value}
            accessibilityRole="radio"
            accessibilityState={{ checked: active, disabled: option.disabled }}
            disabled={option.disabled}
            onPress={() => {
              if (!active) onPick(option.value);
            }}
            style={({ pressed }) => {
              const l = active ? 24 : pressed ? 4 : left;
              const r = active ? 24 : pressed ? 4 : right;
              return {
                flexGrow: 1,
                minHeight: 48,
                minWidth: 48,
                paddingHorizontal: 9,
                paddingVertical: 8,
                alignItems: "center",
                justifyContent: "center",
                borderTopLeftRadius: l,
                borderBottomLeftRadius: l,
                borderTopRightRadius: r,
                borderBottomRightRadius: r,
                backgroundColor: option.disabled
                  ? c.disabled
                  : active
                    ? c.primary
                    : pressed
                      ? c.pressed
                      : c.tonal,
              };
            }}
          >
            <Text
              style={{
                color: option.disabled
                  ? c.muted
                  : active
                    ? c.onPrimary
                    : c.text,
                fontSize: 14,
                fontWeight: "700",
              }}
            >
              {option.label}
            </Text>
          </Pressable>
        );
      })}
    </View>
  );
}

export const rowShape = (
  first: boolean,
  last: boolean,
  outer = 24,
  inner = 6,
) => ({
  borderTopLeftRadius: first ? outer : inner,
  borderTopRightRadius: first ? outer : inner,
  borderBottomLeftRadius: last ? outer : inner,
  borderBottomRightRadius: last ? outer : inner,
});

/** 한 묶음으로 보이는 목록 줄. `checked`를 주면 하나를 고르는 줄이 된다. */
export function Rows({
  label,
  items,
}: {
  label?: string;
  items: {
    key: string;
    label: string;
    note?: string;
    icon?: LucideIcon;
    trailing?: LucideIcon;
    checked?: boolean;
    disabled?: boolean;
    onPress: () => void;
  }[];
}) {
  const c = useColors();
  const picking = items.some((item) => item.checked !== undefined);
  return (
    <View
      accessibilityRole={picking ? "radiogroup" : undefined}
      accessibilityLabel={label}
      style={{ gap: 2 }}
    >
      {items.map((item, i) => {
        const { icon: Icon, trailing: Trailing, checked, disabled } = item;
        const ink = disabled ? c.muted : checked ? c.onTint : c.text;
        return (
          <Pressable
            key={item.key}
            accessibilityRole={picking ? "radio" : "button"}
            accessibilityState={picking ? { checked, disabled } : { disabled }}
            disabled={disabled}
            onPress={item.onPress}
            style={({ pressed }) => ({
              flexDirection: "row",
              alignItems: "center",
              gap: 14,
              minHeight: 56,
              paddingHorizontal: 18,
              paddingVertical: 10,
              backgroundColor: pressed ? c.pressed : checked ? c.tint : c.soft,
              ...rowShape(i === 0, i === items.length - 1),
            })}
          >
            {Icon && <Icon size={22} color={disabled ? c.muted : c.primary} />}
            <View style={{ flex: 1, gap: 2 }}>
              <Text
                style={{
                  color: ink,
                  fontSize: 16,
                  fontWeight: checked ? "800" : "600",
                }}
              >
                {item.label}
              </Text>
              {!!item.note && (
                <Text style={{ color: c.muted, fontSize: 13 }}>
                  {item.note}
                </Text>
              )}
            </View>
            {checked ? (
              <Check size={22} color={c.onTint} />
            ) : (
              Trailing && <Trailing size={20} color={c.muted} />
            )}
          </Pressable>
        );
      })}
    </View>
  );
}

/** 펼치고 접는 줄 */
export function Disclosure({
  label,
  open,
  onPress,
}: {
  label: string;
  open: boolean;
  onPress: () => void;
}) {
  const c = useColors();
  const Icon = open ? ChevronUp : ChevronDown;
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ expanded: open }}
      onPress={onPress}
      style={({ pressed }) => ({
        flexDirection: "row",
        alignItems: "center",
        gap: 10,
        minHeight: 52,
        paddingHorizontal: 18,
        paddingVertical: 10,
        borderRadius: pressed ? 12 : 18,
        backgroundColor: pressed ? c.pressed : c.tonal,
      })}
    >
      <Text style={{ flex: 1, color: c.text, fontSize: 15, fontWeight: "700" }}>
        {label}
      </Text>
      <Icon size={20} color={c.text} />
    </Pressable>
  );
}

/** 아이콘 위, 이름 아래의 빠른 동작 */
export function Shortcut({
  icon: Icon,
  label,
  onPress,
  primary = false,
  expanded,
  hint,
}: {
  icon: LucideIcon;
  label: string;
  onPress: () => void;
  primary?: boolean;
  expanded?: boolean;
  hint?: string;
}) {
  const c = useColors();
  const on = primary || expanded;
  const ink = primary ? c.onPrimary : expanded ? c.onTint : c.text;
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={hint ?? label}
      accessibilityState={expanded === undefined ? {} : { expanded }}
      onPress={onPress}
      style={({ pressed }) => ({
        flexGrow: 1,
        minWidth: 74,
        minHeight: 68,
        gap: 5,
        padding: 8,
        alignItems: "center",
        justifyContent: "center",
        borderRadius: pressed || expanded ? 14 : 24,
        backgroundColor: pressed
          ? primary
            ? c.primaryPressed
            : c.pressed
          : on
            ? primary
              ? c.primary
              : c.tint
            : c.tonal,
      })}
    >
      <Icon size={24} color={ink} />
      <Text style={{ color: ink, fontSize: 13, fontWeight: "700" }}>
        {label}
      </Text>
    </Pressable>
  );
}

export function Tool({
  icon: Icon,
  label,
  onPress,
  on = false,
  flat = false,
  tonal = false,
  busy = false,
  checked,
}: {
  icon: LucideIcon;
  label: string;
  onPress: () => void;
  on?: boolean;
  /** 지도 위가 아니면 그림자를 쓰지 않는다. */
  flat?: boolean;
  tonal?: boolean;
  busy?: boolean;
  /** 켜고 끄는 단추일 때만 준다. */
  checked?: boolean;
}) {
  const c = useColors();
  return (
    <Pressable
      accessibilityLabel={label}
      accessibilityRole={checked === undefined ? "button" : "switch"}
      accessibilityState={checked === undefined ? { busy } : { checked, busy }}
      onPress={onPress}
      style={({ pressed }) => ({
        width: 48,
        height: 48,
        borderRadius: on || pressed ? 16 : 24,
        backgroundColor: on
          ? pressed
            ? c.primaryPressed
            : c.primary
          : pressed
            ? c.pressed
            : tonal
              ? c.tonal
              : flat
                ? "transparent"
                : c.surface,
        justifyContent: "center",
        alignItems: "center",
        elevation: flat || tonal ? 0 : 3,
      })}
    >
      <Icon size={24} color={on ? c.onPrimary : c.text} />
    </Pressable>
  );
}

/** 안드로이드 기본 알림창 대신 쓰는 확인 창 */
export function Dialog({
  title,
  message,
  confirm,
  onConfirm,
  onClose,
}: {
  title: string;
  message: string;
  /** 없으면 확인 단추 하나만 보인다. */
  confirm?: string;
  onConfirm?: () => void;
  onClose: () => void;
}) {
  const c = useColors();
  return (
    <Modal
      transparent
      animationType="fade"
      statusBarTranslucent
      navigationBarTranslucent
      onRequestClose={onClose}
    >
      <View style={{ flex: 1, justifyContent: "center", padding: 28 }}>
        <Pressable
          accessibilityLabel="바깥 영역 닫기"
          onPress={onClose}
          style={{
            position: "absolute",
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            backgroundColor: c.scrim,
          }}
        />
        <View
          accessibilityViewIsModal
          style={{
            width: "100%",
            maxWidth: 400,
            alignSelf: "center",
            gap: 12,
            padding: 24,
            borderRadius: 28,
            backgroundColor: c.surface,
          }}
        >
          <Text
            accessibilityRole="header"
            style={{ color: c.text, fontSize: 22, fontWeight: "800" }}
          >
            {title}
          </Text>
          <Text style={{ color: c.muted, fontSize: 15, lineHeight: 22 }}>
            {message}
          </Text>
          <View
            style={{
              flexDirection: "row",
              flexWrap: "wrap",
              justifyContent: "flex-end",
              gap: 8,
              marginTop: 8,
            }}
          >
            {confirm ? (
              <>
                <Action text label="취소" onPress={onClose} />
                <Action
                  primary
                  label={confirm}
                  onPress={() => {
                    onClose();
                    onConfirm?.();
                  }}
                />
              </>
            ) : (
              <Action primary label="확인" onPress={onClose} />
            )}
          </View>
        </View>
      </View>
    </Modal>
  );
}

/** 화면 전체를 쓰는 창. 뒤로 가기와 화살표가 같은 일을 한다. */
export function Page({
  title,
  onClose,
  children,
  footer,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
}) {
  const c = useColors(),
    insets = useSafeAreaInsets();
  return (
    <Modal
      animationType="slide"
      statusBarTranslucent
      navigationBarTranslucent
      onRequestClose={onClose}
    >
      <View
        style={{ flex: 1, backgroundColor: c.bg, paddingTop: insets.top + 8 }}
      >
        <View
          style={{
            flexDirection: "row",
            alignItems: "center",
            gap: 4,
            paddingHorizontal: 8,
            paddingBottom: 8,
          }}
        >
          <Tool flat icon={ArrowLeft} label="뒤로" onPress={onClose} />
          <Text
            accessibilityRole="header"
            style={{ flex: 1, color: c.text, fontSize: 24, fontWeight: "800" }}
          >
            {title}
          </Text>
        </View>
        <ScrollView
          style={{ flex: 1 }}
          contentContainerStyle={{ gap: 12, padding: 16 }}
        >
          {children}
        </ScrollView>
        {footer ? (
          <View
            style={{
              gap: 10,
              paddingHorizontal: 16,
              paddingTop: 12,
              paddingBottom: Math.max(16, insets.bottom + 12),
            }}
          >
            {footer}
          </View>
        ) : null}
      </View>
    </Modal>
  );
}
export function Sheet({
  dragBody = false,
  title,
  onClose,
  children,
}: {
  dragBody?: boolean;
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const c = useColors(),
    insets = useSafeAreaInsets(),
    { height } = useWindowDimensions();
  const [expanded, setExpanded] = useState(false);
  const [atTop, setAtTop] = useState(true);
  const dy = useRef(new Animated.Value(0)).current;
  const reset = () =>
    Animated.spring(dy, {
      toValue: 0,
      useNativeDriver: true,
      overshootClamping: true,
    }).start();
  const cap = Math.min(height - insets.top, height * 0.84);
  const shown = useRef<number>(undefined);
  const dismiss = () => {
    // 크게 펼친 시트는 먼저 줄인다. 내용이 짧아 커지지 않았으면 줄일 것이 없으므로 바로 닫는다.
    if (expanded) setExpanded(false);
    const grown =
      expanded && (shown.current === undefined || shown.current > cap + 1);
    if (!grown) onClose();
    return grown;
  };
  const latest = useRef({ height, dismiss });
  useLayoutEffect(() => {
    latest.current = { height, dismiss };
  });
  const makePan = (body: boolean) => {
    const gesture = Gesture.Pan().runOnJS(true).failOffsetX([-18, 18]);
    if (body) gesture.activeOffsetY(8).failOffsetY(-6);
    else gesture.activeOffsetY([-8, 8]);
    return gesture
      .onStart(() => dy.stopAnimation())
      .onUpdate((e) => dy.setValue(Math.max(0, e.translationY)))
      .onEnd((e, success) => {
        if (!success) {
          reset();
          return;
        }
        const { height, dismiss } = latest.current;
        if (
          e.translationY > Math.min(90, height * 0.1) ||
          (e.translationY > 24 && e.velocityY > 650)
        ) {
          if (dismiss()) reset();
        } else {
          if (e.translationY < -32) setExpanded(true);
          reset();
        }
      })
      .onFinalize((_, success) => {
        if (!success) reset();
      });
  };
  const [drag] = useState(() => makePan(false));
  const [body] = useState(() => makePan(true));
  body.enabled(dragBody && atTop);
  return (
    <Modal
      transparent
      animationType="slide"
      statusBarTranslucent
      navigationBarTranslucent
      onRequestClose={() => void dismiss()}
    >
      <GestureHandlerRootView style={{ flex: 1 }}>
        <View
          style={{
            flex: 1,
            justifyContent: "flex-end",
            backgroundColor: c.scrim,
          }}
        >
          <Pressable
            accessibilityLabel="바깥 영역 닫기"
            style={{ flex: 1 }}
            onPress={onClose}
          />
          <Animated.View
            onLayout={(e) => {
              shown.current = e.nativeEvent.layout.height;
            }}
            style={{
              transform: [{ translateY: dy }],
              maxHeight: expanded ? height - insets.top : cap,
              backgroundColor: c.surface,
              borderTopLeftRadius: 32,
              borderTopRightRadius: 32,
              paddingHorizontal: 20,
            }}
          >
            <GestureDetector gesture={drag}>
              <View collapsable={false}>
                <View
                  style={{
                    alignSelf: "center",
                    width: 36,
                    height: 4,
                    borderRadius: 2,
                    marginVertical: 12,
                    backgroundColor: c.outline,
                  }}
                />
                <View
                  style={{
                    flexDirection: "row",
                    alignItems: "center",
                    gap: 10,
                    paddingBottom: 10,
                  }}
                >
                  <Text
                    accessibilityRole="header"
                    numberOfLines={2}
                    style={{
                      flex: 1,
                      fontSize: 24,
                      fontWeight: "800",
                      letterSpacing: -0.6,
                      color: c.text,
                    }}
                  >
                    {title}
                  </Text>
                  <Tool tonal label="닫기" icon={X} onPress={onClose} />
                </View>
              </View>
            </GestureDetector>
            <View style={{ flexShrink: 1 }}>
              <GestureDetector gesture={body}>
                <View collapsable={false} style={{ flexShrink: 1 }}>
                  <ScrollView
                    onScroll={(e) => {
                      setAtTop(e.nativeEvent.contentOffset.y <= 1);
                    }}
                    scrollEventThrottle={16}
                    overScrollMode="never"
                    keyboardShouldPersistTaps="handled"
                    contentContainerStyle={{
                      gap: 14,
                      paddingBottom: Math.max(28, insets.bottom + 16),
                    }}
                  >
                    {children}
                  </ScrollView>
                </View>
              </GestureDetector>
            </View>
          </Animated.View>
        </View>
      </GestureHandlerRootView>
    </Modal>
  );
}
