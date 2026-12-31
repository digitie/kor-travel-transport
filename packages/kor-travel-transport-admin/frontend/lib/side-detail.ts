/** 상세를 목록 옆의 카드로 띄우는 넓은 화면. 눕힌 휴대폰처럼 낮은 화면은 뺀다. public-map.css와 같다. */
export const SIDE_DETAIL = "(min-width: 75rem) and (min-height: 30.01rem)";
/** 상세 카드(390px)와 그 왼쪽 여백(16px)이 지도를 가리는 폭. */
export const SIDE_INSET = 406;
/** 유가 지도의 왼쪽 칸이 있는 화면. 낮은 화면은 폭 480px부터 칸을 나눠 지도의 높이를 지킨다. public-fuel-toolbar.css와 같다. */
export const FUEL_PANEL = "(min-width: 64rem), (min-width: 30rem) and (max-height: 30rem)";
/** 지도를 직접 움직였는지. MapLibre는 손짓과 키보드 이동에 `originalEvent`를 담는다. */
export const movedByHand = (event: object) => Boolean("originalEvent" in event && event.originalEvent || "byHand" in event && event.byHand);

/** `sheet`가 지도의 아래쪽에서 가린 높이. 옆 칸에 있으면 0이다. */
export function coveredBelow(container: Element, sheet: Element | null) {
  if (!sheet) return 0;
  const map = container.getBoundingClientRect(), box = sheet.getBoundingClientRect();
  return box.left < map.right - 1 && box.right > map.left + 1 ? Math.max(0, map.bottom - Math.max(box.top, map.top)) : 0;
}

/** 유가 목록 시트가 지도를 가린 높이. 휴대폰은 지도가 목록 위에서 끝나고 둥근 모서리만큼(24px)만 겹치므로 세지 않는다. */
export function listCover(container: Element) {
  const covered = coveredBelow(container, document.querySelector(".fuel-station-panel"));
  return covered > 25 ? covered : 0;
}
