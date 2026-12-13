import { expect, test, type Page, type WebSocketRoute } from "@playwright/test";

const origin = process.env.E2E_BASE_URL ?? "http://127.0.0.1:12305";
const socketUrl = "ws://127.0.0.1:12552/v1/ops/live";
const at = "2026-12-13T07:00:00+09:00";
const runId = "f74553e4-b136-46f6-a731-42fad6543dfa";
const requestId = "f8cf702e-5749-43b1-9443-017711876402";
const ledger = "dcf28811-dcda-4715-8b55-d0c921564ba9";

function envelope(data: object, extra = {}) {
  return { data, meta: { request_id: requestId, duration_ms: 0, generated_at: at, ...extra } };
}
function record(id: string, message: string) {
  return { log_id: id, source: "system", level: "WARNING", app: "transport", at, message };
}
function event(sub: string, seq: string, message: string) {
  return { type: "event", topic: "log.tail", key: seq, kind: "append", seq, ts: at, sub_ids: [sub], data: record(seq, message) };
}
type Spec = { sub_id: string; topic: string; since: string };
type Frame = { type: "subscribe"; id: string; subs: Spec[] };

async function session(page: Page, capabilities = ["overview", "dagster", "logs", "live"]) {
  await page.context().addCookies([{
    name: "kor_travel_transport_admin_session", value: "isolated-e2e", url: origin, httpOnly: true, sameSite: "Strict",
  }]);
  await page.route("**/api/ops/capabilities", route => route.fulfill({ json: envelope({
    capabilities, topics: ["log.tail"], actions: ["run.force_terminate"],
  }) }));
}

function greeting(socket: WebSocketRoute) {
  socket.send(JSON.stringify({
    type: "hello", conn_id: "test", ledger_id: ledger, server_time: at,
    lease_expires_at: at, hb_interval_ms: 15_000, max_frame_bytes: 16_384,
    topics_allowed: ["log.tail"], replay: { purged_through: "0", max_events: 500 },
  }));
}

test("continues from delivered cursor after 1012 and resnapshots on reset", async ({ page }) => {
  await session(page);
  let tickets = 0;
  let snapshotCursor = "12";
  let sockets = 0;
  const subscribed: { socket: WebSocketRoute; spec: Spec; connection: number }[] = [];
  await page.route("**/api/ops/live-ticket", route => route.fulfill({ json: { ticket: `fixture-${++tickets}` } }));
  await page.route("**/api/ops/logs?**", route => route.fulfill({ json: envelope({
    items: [record(snapshotCursor, `snapshot-${snapshotCursor}`)],
  }, { ledger_id: ledger, live_cursor: snapshotCursor }) }));
  await page.routeWebSocket(socketUrl, socket => {
    const connection = ++sockets;
    socket.onMessage(message => {
      const frame = JSON.parse(String(message)) as Frame;
      if (frame.type !== "subscribe") return;
      const spec = frame.subs[0];
      subscribed.push({ socket, spec, connection });
      socket.send(JSON.stringify({ type: "subscribed", id: frame.id, subs: [{ sub_id: spec.sub_id }] }));
    });
    greeting(socket);
  });

  await page.goto("/ops?view=logs");
  await expect(page.getByText("snapshot-12", { exact: true })).toBeVisible();
  await expect.poll(() => subscribed.map(row => row.spec.since)).toEqual(["12"]);
  const first = subscribed[0];
  first.socket.send(JSON.stringify(event(first.spec.sub_id, "13", "socket-marker")));
  await expect(page.getByText("socket-marker", { exact: true })).toBeVisible();
  first.socket.send(JSON.stringify({ type: "bye", code: 1012, reason: "ledger_reset", reconnect_after_ms: 0 }));
  await first.socket.close({ code: 1012, reason: "ledger_reset" });

  await expect.poll(() => subscribed.map(row => [row.connection, row.spec.since])).toEqual([[1, "12"], [2, "13"]]);
  expect(tickets).toBe(2);
  snapshotCursor = "55";
  const second = subscribed[1];
  second.socket.send(JSON.stringify({ type: "reset", reason: "window_exceeded", sub_id: second.spec.sub_id }));
  await expect(page.getByText("snapshot-55", { exact: true })).toBeVisible();
  await expect.poll(() => subscribed.at(-1)?.spec.since).toBe("55");
});

test("uses the HTTP ledger polling fallback when the socket cannot connect", async ({ page }) => {
  await session(page);
  await page.route("**/api/ops/live-ticket", route => route.fulfill({ json: { ticket: "fixture-poll" } }));
  await page.routeWebSocket(socketUrl, socket => socket.close({ code: 1008, reason: "unavailable" }));
  await page.route("**/api/ops/logs?**", route => route.fulfill({ json: envelope({ items: [] }, {
    ledger_id: ledger, live_cursor: "40",
  }) }));
  const since: string[] = [];
  await page.route("**/api/ops/live/events?**", route => {
    const encoded = new URL(route.request().url()).searchParams.get("subs") ?? "";
    const [spec] = JSON.parse(Buffer.from(encoded, "base64url").toString("utf8")) as Spec[];
    since.push(spec.since);
    return route.fulfill({ json: envelope({
      ledger_id: ledger, events: [event(spec.sub_id, "41", "polling-marker")],
      resets: [], delivered_through: { [spec.sub_id]: "41" },
    }) });
  });
  await page.goto("/ops?view=logs");
  await expect(page.getByText("polling-marker", { exact: true })).toBeVisible({ timeout: 24_000 });
  expect(since[0]).toBe("40");
});

test("tier three requires the exact phrase and recovery rechecks the same action", async ({ page }) => {
  await session(page);
  const path = `/api/ops/dagster/runs/${runId}`;
  const action = "run.force_terminate";
  const target = { kind: "run", id: runId };
  const confirmation = runId.slice(0, 8);
  const reason = "운영자가 정체 상태와 실행 범위를 확인했습니다";
  let actionId = "";
  let submissions = 0;
  let recoveries = 0;
  await page.route(`**${path}`, route => route.fulfill({ json: envelope({
    run: { run_id: runId, job_key: "transport:fuel_collection_job", status: "CANCELING", started_at: at, ended_at: null, duration_ms: null },
    steps: [], tags: {}, allowed_actions: [{ action, tier: 3, confirm_phrase: confirmation }],
  }) }));
  await page.route(`**${path}/stall`, route => route.fulfill({ json: envelope({ stalled: false }) }));
  await page.route(`**${path}/events?**`, route => route.fulfill({ json: envelope({ items: [] }) }));
  const result = () => ({ action, target, action_id: actionId, result: recoveries ? "accepted" : "unknown" });
  await page.route("**/api/ops/actions", route => {
    submissions++;
    actionId = route.request().headers()["idempotency-key"];
    expect(actionId).toMatch(/^[a-f0-9-]{36}$/);
    expect(route.request().postDataJSON()).toMatchObject({ action, target, reason, confirm_text: confirmation });
    return route.fulfill({ status: 202, json: envelope(result()) });
  });
  await page.route("**/api/ops/actions/*", route => {
    expect(new URL(route.request().url()).pathname).toBe(`/api/ops/actions/${actionId}`);
    return route.fulfill({ json: envelope(result()) });
  });
  await page.route("**/api/ops/actions/*/recover", route => {
    expect(new URL(route.request().url()).pathname).toBe(`/api/ops/actions/${actionId}/recover`);
    expect(route.request().postDataJSON()).toEqual({ reason, confirm_text: confirmation });
    recoveries++;
    return route.fulfill({ json: envelope(result()) });
  });

  await page.goto(`/ops?view=run&id=${runId}`);
  await page.getByRole("button", { name: "강제 종료", exact: true }).click();
  const dialog = page.getByRole("alertdialog");
  const execute = dialog.getByRole("button", { name: "강제 종료", exact: true });
  await expect(execute).toBeDisabled();
  await dialog.getByRole("textbox").nth(0).fill(reason);
  await dialog.getByRole("textbox").nth(1).fill("incorrect");
  await expect(execute).toBeDisabled();
  await dialog.getByRole("textbox").nth(1).fill(confirmation);
  await execute.click();
  await page.getByRole("link", { name: "동작 복구" }).click();
  await expect(page.getByText("결과 미확정", { exact: false })).toBeVisible();
  await page.getByLabel("복구 사유").fill(reason);
  await page.getByLabel("강제 종료 확인 문구", { exact: false }).fill(confirmation);
  await page.getByRole("button", { name: "복구 요청" }).click();
  await expect(page.getByText("수락됨", { exact: true })).toBeVisible();
  expect({ submissions, recoveries }).toEqual({ submissions: 1, recoveries: 1 });
});

for (const width of [375, 1280]) {
  test(`resources keep host data visible during a database outage at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await session(page, ["resources"]);
    await page.route("**/api/ops/resources", route => route.fulfill({ json: envelope({
      hosts: ["n150", "odroid"].map(host => ({
        host, sampled_at: at, cpu_pct: 0, load1: 1, mem_used_bytes: 1024, mem_total_bytes: 2048,
        disks: [{ mount: "/", used_bytes: 512, total_bytes: 1024, avail_bytes: 400 }], psi: null,
      })),
      containers: [{ name: "kor-travel-transport-dagster-code-server", host: "odroid", sampled: false }],
      db: null, valkey: null, concurrency: null, run_queue: null,
    }, { sources: [
      { name: "prometheus", status: "stale", checked_at: at, reason: "INCOMPLETE_SAMPLES" },
      { name: "postgres", status: "unavailable", checked_at: at },
    ] }) }));

    await page.goto("/ops");
    const nav = page.getByRole("navigation", { name: "운영 콘솔 화면" });
    await nav.getByRole("link", { name: "자원·실시간 지표", exact: true }).click();
    await expect(nav.locator('[aria-current="page"]')).toHaveAttribute("href", "/ops?view=resources");
    await expect(page.getByRole("heading", { level: 1, name: "교통 - 자원·실시간 지표" })).toBeVisible();
    await expect(page).toHaveURL(/\/ops\?view=resources$/);
    const host = page.getByRole("region", { name: "odroid" });
    await expect(host).toContainText("0.0%");
    await expect(page.getByRole("region", { name: "PostgreSQL" })).toContainText("확인 불가");
    await expect(page.getByText("앱별 표본 확인 불가")).toBeVisible();
    const first = await page.getByRole("region", { name: "n150" }).boundingBox();
    const second = await host.boundingBox();
    expect(width < 1024 ? second!.y > first!.y : second!.x > first!.x).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  });
}
