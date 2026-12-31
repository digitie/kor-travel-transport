import { useRef, useState, useEffect, useCallback } from "react";
import { Alert, AppState, Linking, ToastAndroid } from "react-native";
import * as Location from "expo-location";
import { activeSession } from "./auth";
import { localFix } from "./locationFix";
import type { Coord } from "./model";

/** `auto`가 "watch"이면 위치 점만 다시 찾고 보던 지도는 옮기지 않는다. */
export function usePosition(
  auto: boolean | "watch",
  move: (p?: Coord) => void,
) {
  const [pos, setPos] = useState<Coord>();
  const [locating, setLocating] = useState(false);
  const follow = useRef(false);
  const active = useRef(false);
  const resume = useRef(false);
  const stop = useRef(() => {});
  const locate = useCallback(
    async (automatic = false, following = true) => {
      const session = activeSession();
      if (!session) return;
      stop.current();
      active.current = true;
      let live = true,
        fresh = false,
        preview = false,
        latest = 0;
      let watch: Location.LocationSubscription | undefined;
      let timer: ReturnType<typeof setTimeout> | undefined;
      follow.current = following;
      resume.current = false;
      setLocating(true);
      const signal = session.controller.signal;
      stop.current = () => {
        signal.removeEventListener("abort", stop.current);
        live = false;
        clearTimeout(timer);
        watch?.remove();
      };
      signal.addEventListener("abort", stop.current);
      function settings(gps: boolean) {
        active.current = false;
        const open = () => {
          resume.current = true;
          void (
            gps
              ? Linking.sendIntent("android.settings.LOCATION_SOURCE_SETTINGS")
              : Linking.openSettings()
          ).catch(() =>
            ToastAndroid.show(
              "휴대전화 설정에서 위치를 켜 주세요.",
              ToastAndroid.LONG,
            ),
          );
        };
        if (automatic) {
          resume.current = true;
          ToastAndroid.show(
            gps
              ? "위치 기능이 꺼져 있어요."
              : "내 위치 버튼에서 위치 권한을 설정할 수 있어요.",
            ToastAndroid.SHORT,
          );
          return;
        }
        Alert.alert(
          "현재 위치 사용",
          gps
            ? "휴대전화의 위치 기능을 켜 주세요."
            : "앱에 위치 권한을 허용해 주세요.",
          [{ text: "취소" }, { text: "설정", onPress: open }],
        );
      }
      function accept(value: Location.LocationObject | null, cached = false) {
        if (!live || !value || value.timestamp < latest || (cached && fresh))
          return;
        const point = localFix(value, Date.now(), cached);
        if (!point) return;
        latest = value.timestamp;
        setPos(point);
        if (follow.current && !fresh) move(point);
        if (cached) {
          preview = true;
          return;
        }
        fresh = true;
        clearTimeout(timer);
        setLocating(false);
      }
      try {
        const prior = await Location.getForegroundPermissionsAsync();
        if (!live) return;
        const perm =
          prior.granted ||
          !prior.canAskAgain ||
          (automatic && prior.status === "denied")
            ? prior
            : await Location.requestForegroundPermissionsAsync();
        if (!live) return;
        if (!perm.granted) {
          setLocating(false);
          setPos(undefined);
          settings(false);
          return;
        }
        const enabled = await Location.hasServicesEnabledAsync();
        if (!live) return;
        if (!enabled) {
          setLocating(false);
          setPos(undefined);
          settings(true);
          return;
        }
        timer = setTimeout(() => {
          if (!live || fresh) return;
          setLocating(false);
          if (preview) {
            setPos(undefined);
            if (follow.current) move();
          }
          ToastAndroid.show(
            "위치 신호를 기다리는 중입니다. 내 위치 버튼으로 다시 시도할 수 있어요.",
            ToastAndroid.LONG,
          );
        }, 15000);
        void Location.getLastKnownPositionAsync({
          maxAge: 60000,
          requiredAccuracy: 250,
        })
          .then((v) => accept(v, true))
          .catch(() => {});
        // A delayed fix must still be delivered after the progress indicator stops.
        const options = {
          accuracy: Location.Accuracy.High,
          mayShowUserSettingsDialog: !automatic,
        };
        const update = () => {
          if (live && !fresh)
            void Location.getCurrentPositionAsync({
              ...options,
              mayShowUserSettingsDialog: false,
            })
              .then((v) => accept(v))
              .catch(() => {});
        };
        update();
        const tracker = await Location.watchPositionAsync(
          { ...options, distanceInterval: 15, timeInterval: 5000 },
          (v) => accept(v),
          update,
        );
        if (live) watch = tracker;
        else tracker.remove();
      } catch {
        if (live && !fresh) {
          setLocating(false);
          ToastAndroid.show(
            "위치 신호를 확인할 수 없습니다. 내 위치 버튼으로 다시 시도해 주세요.",
            ToastAndroid.LONG,
          );
        }
      }
    },
    [move],
  );
  useEffect(() => {
    if (auto) void locate(true, auto !== "watch");
    const sub = AppState.addEventListener("change", (s) => {
      if (s !== "active" || !activeSession()) return;
      if (resume.current && follow.current) {
        void locate(true);
        return;
      }
      if (!active.current) return;
      const session = stop.current;
      void Promise.all([
        Location.getForegroundPermissionsAsync(),
        Location.hasServicesEnabledAsync(),
      ])
        .then(([permission, enabled]) => {
          if (
            session !== stop.current ||
            !active.current ||
            (permission.granted && enabled)
          )
            return;
          session();
          active.current = false;
          resume.current = true;
          setLocating(false);
          setPos(undefined);
          if (follow.current) move();
        })
        .catch(() => {});
    });
    return () => {
      active.current = false;
      sub.remove();
      stop.current();
    };
  }, [auto, locate, move]);
  const cancelFollow = useCallback(() => {
    follow.current = false;
  }, []);
  return { pos, locate, locating, cancelFollow };
}
