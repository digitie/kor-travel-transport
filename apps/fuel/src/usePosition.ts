import {
  useRef,
  useState,
  useEffect,
  useCallback,
  type RefObject,
} from "react";
import { Alert, AppState, Linking, ToastAndroid } from "react-native";
import * as Location from "expo-location";
import { activeSession } from "./auth";
import { localFix } from "./locationFix";
import type { Camera, Coord } from "./model";

/** 내 위치로 가는 중이다. `from`은 단추를 눌러 떠난 자리이고, 앱이 스스로 찾을 때는 없다. */
export type Seek = { from?: Camera };

/**
 * `auto`가 "watch"이면 위치 점만 다시 찾고 보던 지도는 옮기지 않는다.
 * `seek`는 화면이 새로 만들어져도 가던 곳으로 마저 가게 부르는 쪽이 지닌다.
 */
export function usePosition(
  auto: boolean | "watch",
  move: (p?: Coord) => void,
  seek: RefObject<Seek | undefined>,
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
      active.current = false;
      let live = true,
        fresh = false,
        preview = false,
        latest = 0;
      let watch: Location.LocationSubscription | undefined;
      let timer: ReturnType<typeof setTimeout> | undefined;
      follow.current = following;
      if (following) seek.current ??= {};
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
          [
            {
              text: "취소",
              onPress: () => {
                seek.current = undefined;
              },
            },
            { text: "설정", onPress: open },
          ],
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
        seek.current = undefined;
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
        // 권한 창에서 돌아온 것은 위의 물음이 처리한다. 그 뒤부터 돌아올 때마다 켜져 있는지 본다.
        active.current = true;
        timer = setTimeout(() => {
          if (!live || fresh) return;
          setLocating(false);
          if (preview) {
            setPos(undefined);
            if (follow.current) move();
          }
          // 다른 앱을 보는 중이면 알리지 않는다.
          if (AppState.currentState === "background") return;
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
    [move, seek],
  );
  useEffect(() => {
    if (auto) void locate(true, auto !== "watch");
    const sub = AppState.addEventListener("change", (s) => {
      if (s !== "active" || !activeSession()) return;
      if (resume.current && follow.current) {
        void locate(true);
        return;
      }
      if (!active.current && !resume.current) return;
      const session = stop.current;
      void Promise.all([
        Location.getForegroundPermissionsAsync(),
        Location.hasServicesEnabledAsync(),
      ])
        .then(([permission, enabled]) => {
          if (session !== stop.current) return;
          if (permission.granted && enabled) {
            // 설정에서 켜고 돌아왔다. 보던 지도는 옮기지 않고 위치만 다시 보인다.
            if (resume.current) void locate(true, false);
            return;
          }
          if (!active.current) return;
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
      active.current = resume.current = false;
      sub.remove();
      stop.current();
    };
  }, [auto, locate, move]);
  const cancelFollow = useCallback(() => {
    follow.current = false;
    seek.current = undefined;
  }, [seek]);
  return { pos, locate, locating, cancelFollow };
}
