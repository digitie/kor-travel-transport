import { defaultRemember } from "@kor-travel/ui/login-client";
import { useState } from "react";
import {
  ActivityIndicator,
  Pressable,
  ScrollView,
  Text,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Check, Fuel } from "lucide-react-native";
import {
  retryCleanup,
  signIn,
  signOut,
  verifySession,
  type snapshot,
} from "./auth";
import { Action, useColors } from "./ui";

export function Login({ phase, message }: ReturnType<typeof snapshot>) {
  const [remember, setRemember] = useState(defaultRemember("google"));
  const c = useColors();
  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: c.bg }}>
      <ScrollView
        contentContainerStyle={{
          flexGrow: 1,
          justifyContent: "center",
          padding: 24,
        }}
      >
        <View
          style={{ maxWidth: 380, width: "100%", alignSelf: "center", gap: 16 }}
        >
          <View
            style={{
              width: 80,
              height: 80,
              borderRadius: 28,
              alignItems: "center",
              justifyContent: "center",
              backgroundColor: c.tint,
            }}
          >
            <Fuel color={c.onTint} size={40} />
          </View>
          <Text
            accessibilityRole="header"
            style={{ color: c.text, fontSize: 32, fontWeight: "800" }}
          >
            유가 지도
          </Text>
          {message && (
            <Text accessibilityLiveRegion="polite" style={{ color: c.text }}>
              {message}
            </Text>
          )}
          {phase === "guest" ? (
            <>
              <Text style={{ color: c.muted, fontSize: 16, lineHeight: 24 }}>
                주유소와 가격 정보를 보려면 Google 계정으로 로그인해 주세요.
              </Text>
              <Pressable
                accessibilityRole="checkbox"
                accessibilityState={{ checked: remember }}
                onPress={() => setRemember((v) => !v)}
                style={({ pressed }) => ({
                  flexDirection: "row",
                  alignItems: "center",
                  gap: 14,
                  minHeight: 56,
                  paddingHorizontal: 18,
                  borderRadius: pressed ? 12 : 20,
                  backgroundColor: pressed ? c.pressed : c.soft,
                })}
              >
                <View
                  style={{
                    width: 24,
                    height: 24,
                    borderRadius: 7,
                    borderWidth: 2,
                    alignItems: "center",
                    justifyContent: "center",
                    borderColor: remember ? c.primary : c.outline,
                    backgroundColor: remember ? c.primary : c.surface,
                  }}
                >
                  {remember && (
                    <Check color={c.onPrimary} size={16} strokeWidth={3} />
                  )}
                </View>
                <Text style={{ color: c.text, fontSize: 16, flexShrink: 1 }}>
                  로그인 상태 유지 (30일)
                </Text>
              </Pressable>
              <Action
                primary
                large
                label="Google로 로그인"
                onPress={() => void signIn(remember)}
              />
            </>
          ) : phase === "retry" ? (
            <>
              <Action
                primary
                large
                label="다시 확인"
                onPress={() => void verifySession()}
              />
              <Action
                large
                outline
                label="로그아웃"
                onPress={() => void signOut()}
              />
            </>
          ) : phase === "cleanup" ? (
            <Action
              primary
              large
              label="다시 삭제"
              onPress={() => void retryCleanup()}
            />
          ) : (
            <ActivityIndicator
              color={c.primary}
              accessibilityLabel="로그인 확인 중"
            />
          )}
        </View>
      </ScrollView>
    </SafeAreaView>
  );
}
