import { useState, type ReactNode } from "react";
import {
  Modal,
  Pressable,
  View,
  Text,
  ScrollView,
  useColorScheme,
  useWindowDimensions,
  PanResponder,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { X, type LucideIcon } from "lucide-react-native";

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
};
export const useColors = () => (useColorScheme() === "dark" ? night : day);

export function Action({
  label,
  onPress,
  primary = false,
  disabled = false,
}: {
  label: string;
  onPress: () => void;
  primary?: boolean;
  disabled?: boolean;
}) {
  const c = useColors();
  return (
    <Pressable
      accessibilityRole="button"
      disabled={disabled}
      onPress={onPress}
      style={({ pressed }) => ({
        borderRadius: 20,
        paddingHorizontal: 15,
        minHeight: 48,
        paddingVertical: 9,
        alignItems: "center",
        justifyContent: "center",
        backgroundColor: primary ? c.primary : c.soft,
        opacity: disabled ? 0.5 : pressed ? 0.72 : 1,
      })}
    >
      <Text
        style={{
          color: primary ? c.onPrimary : c.text,
          fontWeight: "700",
          fontSize: 15,
        }}
      >
        {label}
      </Text>
    </Pressable>
  );
}
export function Chip({
  label,
  onPress,
  selected = false,
  disabled = false,
}: {
  label: string;
  onPress: () => void;
  selected?: boolean;
  disabled?: boolean;
}) {
  const c = useColors();
  return (
    <Pressable
      accessibilityState={{ selected, disabled }}
      accessibilityRole="button"
      disabled={disabled}
      onPress={onPress}
      style={({ pressed }) => ({
        minHeight: 48,
        justifyContent: "center",
        opacity: disabled ? 0.45 : pressed ? 0.72 : 1,
      })}
    >
      <Text
        style={{
          backgroundColor: selected ? c.primary : c.soft,
          color: selected ? c.onPrimary : c.text,
          paddingVertical: 10,
          paddingHorizontal: 14,
          borderRadius: selected ? 13 : 24,
          fontSize: 14,
          fontWeight: "700",
        }}
      >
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
}: {
  icon: LucideIcon;
  label: string;
  onPress: () => void;
  on?: boolean;
}) {
  const c = useColors();
  return (
    <Pressable
      accessibilityLabel={label}
      accessibilityRole="button"
      onPress={onPress}
      style={({ pressed }) => ({
        width: 48,
        height: 48,
        borderRadius: on ? 17 : 24,
        backgroundColor: on ? c.primary : c.surface,
        justifyContent: "center",
        alignItems: "center",
        opacity: pressed ? 0.68 : 1,
        elevation: 3,
      })}
    >
      <Icon size={24} color={on ? c.onPrimary : c.text} />
    </Pressable>
  );
}
export function Sheet({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const c = useColors(),
    insets = useSafeAreaInsets(),
    { height } = useWindowDimensions();
  const [expanded, setExpanded] = useState(false);
  const drag = PanResponder.create({
    onMoveShouldSetPanResponder: (_, g) =>
      Math.abs(g.dy) > 10 && Math.abs(g.dy) > Math.abs(g.dx),
    onPanResponderRelease: (_, g) => {
      if (g.dy > 45) expanded ? setExpanded(false) : onClose();
      if (g.dy < -32) setExpanded(true);
    },
  });
  return (
    <Modal
      transparent
      animationType="slide"
      statusBarTranslucent
      navigationBarTranslucent
      onRequestClose={onClose}
    >
      <View
        style={{
          flex: 1,
          justifyContent: "flex-end",
          backgroundColor: "#001d1747",
        }}
      >
        <Pressable
          accessibilityLabel="바깥 영역 닫기"
          style={{ flex: 1 }}
          onPress={onClose}
        />
        <View
          style={{
            maxHeight: expanded
              ? height - insets.top
              : Math.min(height - insets.top, height * 0.84),
            backgroundColor: c.surface,
            borderTopLeftRadius: 32,
            borderTopRightRadius: 32,
            paddingHorizontal: 20,
          }}
        >
          <View {...drag.panHandlers}>
            <View
              style={{
                alignSelf: "center",
                width: 40,
                height: 5,
                borderRadius: 4,
                marginVertical: 10,
                backgroundColor: c.line,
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
                  fontSize: 23,
                  fontWeight: "800",
                  letterSpacing: -0.6,
                  color: c.text,
                }}
              >
                {title}
              </Text>
              <Tool label="닫기" icon={X} onPress={onClose} />
            </View>
          </View>
          <ScrollView
            keyboardShouldPersistTaps="handled"
            contentContainerStyle={{
              gap: 14,
              paddingBottom: Math.max(28, insets.bottom + 16),
            }}
          >
            {children}
          </ScrollView>
        </View>
      </View>
    </Modal>
  );
}
