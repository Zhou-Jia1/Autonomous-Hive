// Exercise the built entries with entirely local fixtures, including delayed responses.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const dist = process.env.HIVE_TEST_WEB_DIST || path.resolve(__dirname, "../dist");
const origin = "http://127.0.0.1:61299";
const session = { id: "session-a", assistant_id: "assistant-a", title: "本地会话" };
const board = {
  viewer_key: "tenant:a", as_of: "2026-01-01T00:00:00Z", preview_limit: 10, mission_total: 0,
  metrics: { missions: 0, nodes: 0, active_nodes: 0, attention: 0, completed: 0, deliveries: 0, tokens_used: 0 },
  stages: {}, engines: {}, missions: [], blockers: [], deliveries: [], events: [], trend: [],
};

test("workspace entries discard stale projections and revoke a switched identity", { timeout: 40_000 }, async t => {
  const browser = await chromium.launch({ headless: true });
  t.after(() => browser.close());
  for (const [entry, selector] of [["assistant", ".as-conversation-heading"], ["security", ".sc-app"], ["work-screen", ".ws-app"]]) {
    await t.test(entry, async sub => {
      const page = await browser.newPage({ viewport: { width: 1500, height: 980 }, serviceWorkers: "block" });
      sub.after(() => page.close());
      page.setDefaultTimeout(5500);
      const errors = [];
      page.on("pageerror", error => errors.push(error.message));
      let user = "a", paused = false, reads = 0;
      let release, started;
      const pending = new Promise(resolve => { release = resolve; });
      const waiting = new Promise(resolve => { started = resolve; });
      await page.route("**/*", async route => {
        const url = new URL(route.request().url());
        const p = url.pathname;
        if (url.origin !== origin) return route.abort();
        if (p === "/" + entry + "/") return route.fulfill({ path: path.join(dist, entry + ".html") });
        if (/^\/assets\/[\w.-]+$/.test(p)) return route.fulfill({ path: path.join(dist, p.slice(1)) });
        if (p === "/api/auth/me") return route.fulfill({ json: { tenant_id: "tenant", user_id: user, name: "使用者 " + user } });
        if (p === "/api/platform/v1/work-screen") return route.fulfill({ json: board });
        if (p === "/api/platform/v1/security/workspace") return route.fulfill({ json: { projects: [], providers: [], grants: [], capabilities: {} } });
        if (p === "/api/platform/v1/ai/workspace") return route.fulfill({ json: {
          assistants: [{ id: "assistant-a", name: "测试助理" }], sessions: [session], providers: [], grants: [], capabilities: {},
        } });
        if (p === "/api/platform/v1/ai/sessions/session-a") {
          const serial = ++reads;
          return route.fulfill({ json: { session: { ...session, title: "版本 " + serial }, event_cursor: 0, turns: [], messages: [] } });
        }
        if (p === "/api/platform/v1/ai/sessions/session-a/workspace") {
          const serial = reads;
          if (!paused) { paused = true; started(); await pending; }
          return route.fulfill({ json: { artifacts: [{ id: "file", name: "文件版本 " + serial }], tasks: [], files: [], coding_runs: [] } });
        }
        if (p.startsWith("/api/")) return route.fulfill({ json: { items: [] } });
        return route.abort();
      });
      await page.goto(origin + "/" + entry + "/" + (entry === "assistant" ? "?session=session-a" : ""));
      if (entry === "assistant") {
        await waiting;
        await page.getByRole("button", { name: "刷新工作台" }).click();
        await page.getByText("文件版本 2", { exact: true }).waitFor();
        const synced = page.waitForResponse(response => response.url().includes("/events?after="));
        release();
        await synced;
        assert.equal(await page.locator(".as-conversation-heading h1").innerText(), "版本 2");
        assert.equal(await page.getByText("文件版本 1", { exact: true }).count(), 0);
      }
      await page.locator(selector).waitFor();
      user = "b";
      await page.evaluate(() => window.dispatchEvent(new Event("focus")));
      await page.locator(".login").waitFor();
      assert.equal(await page.locator(selector).count(), 0);
      assert.equal((await page.locator("body").innerText()).includes("使用者 a"), false);
      assert.deepEqual(errors, []);
    });
  }
});
