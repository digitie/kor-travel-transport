import type { Page } from "@playwright/test";

/**
 * 지금 자리에 쌓인 창의 기록 수. 창을 닫으면 back-dismiss가 20ms 뒤에 남은 기록을 치운다.
 * 닫은 다음 바로 뒤로 가는 시험은 `expect.poll`로 이 수가 맞을 때까지 기다린다.
 */
export const trailLayers = (page: Page) => page.evaluate(() => (history.state?.ktBack?.above ?? 0) as number);
