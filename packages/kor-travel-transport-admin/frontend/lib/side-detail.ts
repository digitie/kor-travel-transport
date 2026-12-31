/** 상세를 목록 옆의 카드로 띄우는 넓은 화면. 눕힌 휴대폰처럼 낮은 화면은 뺀다. public-map.css와 같다. */
export const SIDE_DETAIL = "(min-width: 75rem) and (min-height: 30.01rem)";
/** 상세 카드(390px)와 그 왼쪽 여백(16px)이 지도를 가리는 폭. */
export const SIDE_INSET = 406;
/** 유가 지도의 왼쪽 칸이 있는 화면. 낮은 화면은 폭 480px부터 칸을 나눠 지도의 높이를 지킨다. public-fuel-toolbar.css와 같다. */
export const FUEL_PANEL = "(min-width: 64rem), (min-width: 30rem) and (max-height: 30rem)";
/** 지도를 직접 움직였는지. MapLibre는 손짓과 키보드 이동에 `originalEvent`를 담는다. */
export const movedByHand = (event: object) => Boolean("originalEvent" in event && event.originalEvent || "byHand" in event && event.byHand);
