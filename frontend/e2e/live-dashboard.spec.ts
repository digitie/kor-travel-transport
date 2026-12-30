import {
  expect,
  test,
  type Locator,
} from "@playwright/test";

const ROUTES = ["/", "/analytics", "/history", "/fees"] as const;
if (process.env.E2E_PARKING_STORAGE_STATE) test.use({ trace: "off", video: "off", screenshot: "off" });

/**
 * A click right after a client-side route change can land before React has finished
 * re-attaching event handlers on a slow connection (confirmed via CDP network throttling
 * against the live site: a plain click silently no-ops, but retrying it a moment later
 * succeeds). `expect(...).toPass()` retries the whole click+check until the interaction
 * actually took effect, instead of failing on the first no-op click.
 */
async function clickUntilEffective(
  trigger: Locator,
  check: () => Promise<void>,
) {
  await expect(async () => {
    await trigger.click();
    await check();
  }).toPass({ timeout: 15_000 });
}

test("주차 웹은 교통 통계·지도·원본 페이지·관리 작업에 권한을 부여하지 않는다", async ({ request }) => {
  for (const path of [
    "transport/collector-status", "transport/highways/traffic", "transport/highways/incidents",
    "transport/fuel/stations", "transport/ev/map", "transport/features/places", "transport/statistics",
    "parking/history?days=30&limit=2", "admin/api-keys", "service/exports/airports", "airports",
  ]) {
    const result = await request.get("/api/backend/v1/" + path, { maxRedirects: 0 });
    expect(result.status(), path).toBe(404);
    expect(result.headers()["x-transport-read-proof"]).toBeUndefined();
  }
});

test("세션 없이 직접 조회하거나 요금을 계산할 수 없다", async ({ request }) => {
  for (const path of ["dashboard/bootstrap", "admin/collector-status", "dashboard/analytics",
    "flights/status", "parking/analytics/timeseries"]) {
    const result = await request.get("/api/backend/v1/" + path, { maxRedirects: 0 });
    expect(result.status(), path).toBe(401);
    expect(result.headers()["x-transport-read-proof"]).toBeUndefined();
  }
  const fee = await request.post("/api/backend/v1/fees/calculate", {
    headers: { origin: "https://pr.digitie.mywire.org" }, data: { airport_code: "GMP" },
  });
  expect(fee.status()).toBe(401);
});

test.describe("live parking-radar dashboard", () => {
  // 로그인된 실서버 검증은 외부에서 제공한 Playwright 상태만 사용한다.
  const state = process.env.E2E_PARKING_STORAGE_STATE;
  test.skip(!state, "실데이터 확인은 로그인된 E2E_PARKING_STORAGE_STATE가 필요합니다.");
  test.use({ storageState: state });

  test("paints current data, remembers selection, and exposes no backup route (ADR-012)", async ({
    page,
    context,
  }) => {
    await page.goto("/", { waitUntil: "domcontentloaded" });
    await expect(page).toHaveTitle("공항 주차 - 현황");
    await expect(
      page.getByRole("combobox", { name: "공항 선택" }),
    ).toBeVisible();
    await expect(
      page
        .locator(
          '[data-testid="desktop-lot-table"], [data-testid="mobile-lot-grid"]',
        )
        .first(),
    ).toBeVisible({
      timeout: 20_000,
    });
    await expect(
      page
        .locator(
          '[data-testid="desktop-lot-table"] tbody tr, [data-testid="mobile-lot-grid"] article',
        )
        .first(),
    ).toBeVisible({
      timeout: 20_000,
    });
    // T-039 regression guard: at desktop viewport width, exactly one of the two lot
    // views must render - `.first()` above passes even if both are visible, which is
    // exactly the bug this test would otherwise miss (a plain custom CSS class silently
    // beat a Tailwind `lg:hidden` utility, so the mobile card grid rendered underneath
    // the desktop table at every width).
    await expect(page.getByTestId("desktop-lot-table")).toBeVisible();
    await expect(page.getByTestId("mobile-lot-grid")).toBeHidden();

    const apiHealth = await page.request.get("/api/backend/health");
    expect(apiHealth.status()).toBe(200);
    const healthPayload = await apiHealth.json();
    expect(healthPayload.status).toBe("ok");
    const expectedReleaseSha = process.env.EXPECTED_RELEASE_SHA;
    if (expectedReleaseSha) {
      expect(healthPayload.release_sha).toBe(expectedReleaseSha);
    }

    const collectorStatus = await page.request.get(
      "/api/backend/v1/admin/collector-status",
    );
    expect(collectorStatus.status()).toBe(200);
    const collectorPayload = await collectorStatus.json();
    expect(collectorPayload.client_mode).toBe("live");
    expect(collectorPayload.scheduler_enabled).toBe(true);
    expect(collectorPayload.collect_interval_seconds).toBe(300);
    expect(collectorPayload.effective_collect_interval_seconds).toBe(180);
    // 5분 공항 run(약 3~4분)과 검사 시점이 겹치면 마지막 실행은 정상적으로 진행 중이다. 격리만 있는 `partial_success`
    // (#263·#269)도 정상 종료로 받는다(2026-12-01 소유자 결정). 진행 중이면 나이를 시작 시각으로 잰다.
    const lastRunStatus = collectorPayload.last_run?.status;
    expect(["success", "partial_success", "running"]).toContain(lastRunStatus);
    expect(collectorPayload.last_run?.trigger).toBe("dagster_airport");
    if (lastRunStatus !== "running") {
      expect(collectorPayload.last_run?.raw_response_count).toBeGreaterThan(0);
    }
    const lastRunFinishedAt = Date.parse(
      lastRunStatus === "running"
        ? collectorPayload.last_run?.started_at
        : collectorPayload.last_run?.finished_at,
    );
    expect(Number.isFinite(lastRunFinishedAt)).toBe(true);
    const lastRunAge = Date.now() - lastRunFinishedAt;
    expect(lastRunAge).toBeGreaterThanOrEqual(0);
    // 공항 schedule은 5분이지만 run 약 3~4분과 공용 Dagster 대기열 때문에 tick이 합쳐져 운영 관측 나이가 평소 2~12분이고,
    // 유가 수집(KST 00·08·16시 시작)과 겹치면 공항 run이 약 8분·대기 약 6분으로 늘어 약 18분까지 간다(2026-12-01 운영 실측).
    // 2026-12-01 소유자 결정: 5분 목표 대신 운영 실측에 맞춘 20분. 매일 05:10 KST 주차 보관 run(대기 + 배치 수 분)과 수동 backfill
    // 중에는 공항 run이 더 기다려 이 상한을 넘을 수 있다 — 그 창의 실패는 수집 고장으로 읽지 않는다.
    const AIRPORT_FRESHNESS_MS = 1_200_000;
    expect(lastRunAge).toBeLessThanOrEqual(AIRPORT_FRESHNESS_MS);
    const latestObservedAt = Date.parse(
      collectorPayload.latest_snapshot_observed_at,
    );
    expect(Number.isFinite(latestObservedAt)).toBe(true);
    const latestAge = Date.now() - latestObservedAt;
    expect(latestAge).toBeGreaterThanOrEqual(0);
    expect(latestAge).toBeLessThanOrEqual(AIRPORT_FRESHNESS_MS);

    const airportSelect = page.getByRole("combobox", { name: "공항 선택" });
    await expect
      .poll(() => airportSelect.locator("option").count(), { timeout: 20_000 })
      .toBeGreaterThan(0);
    const airportOptions = await airportSelect
      .locator("option")
      .allTextContents();
    expect(airportOptions.length).toBeGreaterThan(0);
    if (airportOptions.length > 1) {
      await airportSelect.selectOption({ index: 1 });
      await expect
        .poll(async () =>
          (await context.cookies()).some(
            (cookie) => cookie.name === "parking-radar-selection",
          ),
        )
        .toBe(true);
    }

    // 공개 앱은 백업 화면·백업 프록시를 제공하지 않는다(2026-10-02 사고, ADR-012).
    await expect(page.locator('a[href="/backup"]')).toHaveCount(0);
    expect((await page.request.get("/backup")).status()).toBe(404);
    for (const path of ["v1/admin/backups", "v1/admin/back%75ps", "v1/admin/backups/restore"]) {
      expect((await page.request.get(`/api/backend/${path}`)).status()).toBe(404);
      expect((await page.request.post(`/api/backend/${path}`)).status()).toBe(404);
    }
  });

  test("desktop nav switches routes and marks the active tab", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto("/", { waitUntil: "domcontentloaded" });
    const desktopNav = page.getByRole("navigation", { name: "주요 메뉴" });
    await expect(
      desktopNav.getByRole("link", { name: "현황" }),
    ).toHaveAttribute("aria-current", "page");

    await desktopNav.getByRole("link", { name: "분석" }).click();
    await expect(page).toHaveURL(/\/analytics$/);
    await expect(
      desktopNav.getByRole("link", { name: "분석" }),
    ).toHaveAttribute("aria-current", "page");
    await expect(page.getByRole("tab", { name: "요일별 패턴" })).toBeVisible();

    await clickUntilEffective(
      page.getByRole("tab", { name: "일별 흐름" }),
      () =>
        expect(page.getByRole("tab", { name: "일별 흐름" })).toHaveAttribute(
          "aria-selected",
          "true",
          { timeout: 1_000 },
        ),
    );
  });

  test("주차 공개 화면이 실제 서버에서 공항 전환·분석·시계열·요금 계산을 완료한다", async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 390, height: 844 });
    const exposed: string[] = [];
    page.on("request", req => { if (req.headers()["x-transport-read-proof"]) exposed.push("요청"); });
    page.on("response", res => { if (res.headers()["x-transport-read-proof"]) exposed.push("응답"); });
    const wait = (path: string) => page.waitForResponse(res =>
      new URL(res.url()).pathname === "/api/backend/v1/" + path && res.status() === 200,
    );
    await Promise.all([wait("dashboard/bootstrap"), page.goto("/")]);
    await expect(page.locator('[data-testid="mobile-lot-grid"] article').first()).toBeVisible();
    const airport = page.locator("select").filter({ has: page.locator('option[value="GMP"]') }).first();
    const next = await airport.inputValue() === "GMP" ? "CJU" : "GMP";
    const [changed] = await Promise.all([wait("dashboard/bootstrap"), airport.selectOption(next)]);
    expect(new URL(changed.url()).searchParams.get("airport_code")).toBe(next);
    await Promise.all([wait("dashboard/analytics"), wait("flights/status"), page.goto("/analytics")]);
    await Promise.all([wait("parking/analytics/timeseries"), page.goto("/history")]);
    await Promise.all([wait("dashboard/bootstrap"), page.goto("/fees")]);
    const [fee] = await Promise.all([
      wait("fees/calculate"), page.getByRole("button", { name: "요금 계산", exact: true }).first().click(),
    ]);
    expect(fee.request().method()).toBe("POST");
    expect((await fee.json()).supported).toBe(true);
    await wait("admin/collector-status");
    expect(exposed).toEqual([]);
  });

  test("mobile bottom tabbar navigates routes and tucks 백업 behind 더보기", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/", { waitUntil: "domcontentloaded" });
    const bottomNav = page.getByRole("navigation", { name: "하단 메뉴" });
    await expect(bottomNav.getByRole("link", { name: "현황" })).toHaveAttribute(
      "aria-current",
      "page",
    );

    await bottomNav.getByRole("link", { name: "과거조회" }).click();
    await expect(page).toHaveURL(/\/history$/);
    await expect(
      bottomNav.getByRole("link", { name: "과거조회" }),
    ).toHaveAttribute("aria-current", "page");

    await expect(bottomNav.getByRole("button", { name: "더보기" })).toHaveCount(0);
    await expect(bottomNav.getByRole("link")).toHaveCount(4);
  });

  // "/" keeps the full 320/375/414/768px sweep (established baseline coverage). The other
  // routes mount useAnalyticsData (flight-status is a live, rate-limited upstream) - checking
  // only the narrowest and widest widths there still catches overflow regressions without
  // multiplying live calls across every intermediate breakpoint for a CSS-only assertion.
  for (const width of [320, 375, 414, 768]) {
    test(`does not create page overflow at ${width}px on /`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/", { waitUntil: "domcontentloaded" });
      await expect(
        page.getByRole("combobox", { name: "공항 선택" }),
      ).toBeVisible();
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
      );
      expect(overflow).toBeLessThanOrEqual(1);
    });
  }

  for (const width of [320, 768]) {
    for (const route of ROUTES.filter((route) => route !== "/")) {
      test(`does not create page overflow at ${width}px on ${route}`, async ({
        page,
      }) => {
        await page.setViewportSize({ width, height: 900 });
        await page.goto(route, { waitUntil: "domcontentloaded" });
        await expect(
          page.getByRole("combobox", { name: "공항 선택" }),
        ).toBeVisible();
        const overflow = await page.evaluate(
          () => document.documentElement.scrollWidth - window.innerWidth,
        );
        expect(overflow).toBeLessThanOrEqual(1);
      });
    }
  }
});

test("주차 웹은 위조 증명·다른 출처·경로 변형으로 조회 범위를 넓히지 않는다", async ({ request }) => {
  const bootstrap = "/api/backend/v1/dashboard/bootstrap";
  for (const name of ["x-transport-read-proof", "x-transport-admin-token", "x-transport-map-client", "x-ktt-api-key"]) {
    expect((await request.get(bootstrap, { headers: { [name]: "invalid" } })).status()).toBe(403);
  }
  expect((await request.head(bootstrap)).status()).toBe(404);
  expect((await request.get(bootstrap + "?airport_code=GMP&airport_code=CJU")).status()).toBe(403);
  expect((await request.get("/api/backend/v1/dashboard/%62ootstrap", { maxRedirects: 0 })).status()).toBe(404);
  expect((await request.post("/api/backend/v1/fees/calculate", {
    headers: { origin: "https://other.example" }, data: { airport_code: "GMP" },
  })).status()).toBe(403);
});

test("배포 확인용 health는 인증 없이 공개 메타데이터만 반환한다", async ({ request }) => {
  const path = "/api/backend/health";
  const response = await request.get(path, { maxRedirects: 0 });
  expect(response.status()).toBe(200);
  expect(response.headers()["x-transport-read-proof"]).toBeUndefined();
  const body = await response.json();
  expect(Object.keys(body).sort()).toEqual(["reference_artifacts", "reference_payload_fingerprint", "release_sha", "status"]);
  expect(body.status).toBe("ok");
  expect(body.reference_artifacts).toBe(body.reference_payload_fingerprint === null ? "disabled" : "enabled");
  if (body.reference_payload_fingerprint !== null) expect(body.reference_payload_fingerprint).toMatch(/^[0-9a-f]{64}$/);
  if (process.env.EXPECTED_RELEASE_SHA) expect(body.release_sha).toBe(process.env.EXPECTED_RELEASE_SHA);
  expect((await request.post(path, { maxRedirects: 0 })).status()).toBe(404);
  expect((await request.get("/api/backend/readyz", { maxRedirects: 0 })).status()).toBe(404);
});
