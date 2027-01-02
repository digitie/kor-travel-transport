import type { Linking } from "react-native";
import { callback } from "./auth";
import { receive as receiveCar } from "./carLink";
import { parseLink } from "./model";

export type Entry = { route: ReturnType<typeof parseLink>; sequence: number };

// 지도 링크는 로그인 화면 밖에서 보관한다. 로그인 콜백은 진행 중인 브라우저 세션만 처리하고, 내 차의 값은 `carLink.ts`가 맡는다.
export function listenForLinks(
  links: Pick<typeof Linking, "addEventListener" | "getInitialURL">,
  update: (entry: Entry) => void,
  notify: (message: string) => void,
) {
  let live = true,
    sequence = 0;
  function receive(url: string | null) {
    if (!live || !url || url.startsWith(callback) || receiveCar(url)) return;
    const route = parseLink(url);
    if (route) update({ route, sequence: ++sequence });
    else notify("유효하지 않은 유가 지도 링크입니다.");
  }
  const sub = links.addEventListener("url", ({ url }) => receive(url));
  void links
    .getInitialURL()
    .catch(() => null)
    .then((url) => {
      if (!live || sequence) return;
      receive(url ?? null);
      if (!sequence) update({ route: null, sequence: 0 });
    });
  return () => {
    live = false;
    sub.remove();
  };
}
