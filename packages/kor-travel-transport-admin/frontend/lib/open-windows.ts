/** 지금 열린 창과 상세, 그 제목. */
export const openWindows = () => new Map([...document.querySelectorAll('[role="dialog"], .maplibregl-popup, .public-fuel-detail-layer')]
  .map(element => [element, element.querySelector("h1, h2, h3")?.textContent]));
/** `before` 뒤에 새로 열었거나 다른 곳으로 바꾼 창이 있는가. */
export const openedSince = (before: ReturnType<typeof openWindows>) => [...openWindows()].some(([element, title]) => !before.has(element) || before.get(element) !== title);
