import { expect, test, type Page } from "@playwright/test";

const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=", "base64");

async function openMap(page: Page, failure: "single" | "outage" | "missing" | "html") {
    const transitions: string[] = [];
    page.on("console", message => {
        const match = /^\[VWorldMap\] basemap (degraded|ok)$/.exec(message.text());
        if (match) transitions.push(match[1]);
    });
    const status = failure === "missing" ? 404 : failure === "html" ? 200 : 500;
    let failures = 0;
    let loaded = 0;
    let recovered = false;
    let retryClick: Promise<void> | undefined;
    const headers = { "Access-Control-Allow-Origin": "*", "Cache-Control": "no-store" };
    await page.route("https://api.vworld.kr/**", async route => {
        // 목록 선택으로 추가 요청된 타일이 클릭 전에 복구되어 버튼을 없애지 않게 한다.
        if (retryClick) await retryClick;
        if (recovered || (failure === "single" && failures > 0)) {
            await route.fulfill({ headers, contentType: "image/png", body: png });
            loaded++;
        } else {
            failures++;
            await route.fulfill({ headers, status, contentType: "text/html", body: "<p>mock outage</p>" });
        }
    });
    const firstFailure = page.waitForResponse(response =>
        response.url().startsWith("https://api.vworld.kr/") && response.status() === status);
    await page.goto("/");
    const app = page.frameLocator("#widget");
    await expect(app.locator(".station")).toHaveCount(20);
    await app.getByRole("button", { name: "지도", exact: true }).click();
    await firstFailure;
    await expect(app.locator(".fuel-marker").first()).toBeVisible();
    const pane = app.locator("#map-pane");
    const retry = pane.getByRole("button", { name: /지도 다시 불러오기/ });
    return {
        app, transitions, retry,
        retryAndRecover: () => {
            retryClick = retry.click().then(() => { recovered = true; });
            return retryClick;
        },
        status: pane.getByRole("status").filter({ hasText: /\S/ }),
        failures: () => failures,
        loaded: () => loaded,
        recover: () => { recovered = true; },
    };
}

test("타일 한 장의 500은 정상 지도를 장애로 표시하지 않는다", async ({ page }) => {
    const map = await openMap(page, "single");
    await expect.poll(map.loaded).toBeGreaterThanOrEqual(6);
    expect(map.failures()).toBe(1);
    await expect(map.retry).toHaveCount(0);
    await expect(map.status).toHaveCount(0);
    expect(map.transitions).toEqual([]);
});

test("지도 장애 중 목록 선택을 유지하고 재시도 성공 시 안내를 지운다", async ({ page }) => {
    const map = await openMap(page, "outage");
    await expect(map.retry).toBeVisible();
    await expect(map.status).toContainText("가격·주소 목록은 계속 볼 수 있습니다");
    await map.app.locator(".station").first().click();
    const detail = map.app.locator("#detail");
    await expect(detail).toContainText("금남주유소");
    await map.retryAndRecover();
    await expect.poll(map.loaded).toBeGreaterThanOrEqual(3);
    await expect(map.status).toHaveCount(0);
    await expect(map.retry).toHaveCount(0);
    expect(map.transitions).toEqual(["degraded", "ok"]);
    await expect(detail).toContainText("금남주유소");
    await expect(map.app.locator(".fuel-marker").first()).toBeVisible();
});

test("타일 404가 반복돼도 장애 안내를 띄우지 않는다", async ({ page }) => {
    const map = await openMap(page, "missing");
    await expect.poll(map.failures).toBeGreaterThanOrEqual(8);
    await expect(map.retry).toHaveCount(0);
    await expect(map.status).toHaveCount(0);
    expect(map.transitions).toEqual([]);
});

test("320px에서 재시도가 실패해도 마커를 조작하고 안내를 닫을 수 있다", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 950 });
    const map = await openMap(page, "outage");
    await expect(map.retry).toBeVisible();
    const before = map.failures();
    await map.retry.click();
    await expect.poll(map.failures).toBeGreaterThan(before);
    await expect(map.retry).toBeVisible();
    const markers = map.app.locator(".fuel-marker-host");
    const initialCount = await markers.count();
    await map.app.getByRole("button", { name: /^주유소 \d+곳/ }).first().click();
    await expect.poll(() => markers.count()).toBeGreaterThan(initialCount);
    expect(await map.app.locator("#map-pane").evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
    await map.app.getByRole("button", { name: "바탕지도 안내 닫기" }).click();
    await expect(map.status).toHaveCount(0);
    await expect(map.retry).toHaveCount(0);
    expect(map.transitions).toEqual(["degraded"]);
});

test("타일 대신 공지 HTML이 오다가 정상화되면 자동 재시도로 안내가 사라진다", async ({ page }) => {
    const map = await openMap(page, "html");
    await expect(map.retry).toBeVisible();
    await expect(map.status).toContainText("자동으로 다시 시도합니다");
    map.recover();
    await expect.poll(map.loaded, { timeout: 16_000 }).toBeGreaterThanOrEqual(3);
    await expect(map.status).toHaveCount(0);
    await expect(map.retry).toHaveCount(0);
    expect(map.transitions).toEqual(["degraded", "ok"]);
});
