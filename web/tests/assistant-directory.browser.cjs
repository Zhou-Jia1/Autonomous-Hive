// Run after building web. Set PLAYWRIGHT_MODULE if Playwright is installed outside the project.
// HIVE_TEST_WEB_DIST can point to an isolated build under test.
const assert = require("node:assert/strict");
const { readFile } = require("node:fs/promises");
const { createServer } = require("node:http");
const path = require("node:path");
const { once } = require("node:events");
const { test } = require("node:test");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const directory = { assistants: [], sessions: [], assignments: [], capabilities: {},
  providers: [{ id: "local", name: "测试模型", enabled: true, model: "fixture" }],
  grants: [{ id: "grant", name: "测试授权", revoked: false }] };

test("助理创建等待有效目录；目录失败可重试，失效授权不能提交", { timeout: 30000 }, async t => {
  const dist = process.env.HIVE_TEST_WEB_DIST || path.resolve(__dirname, "../dist");
  const server = createServer(async (request, response) => {
    const url = new URL(request.url, "http://127.0.0.1").pathname;
    const file = url === "/assistant/" ? "assistant.html" : /^\/assets\/[\w.-]+$/.test(url) ? url.slice(1) : null;
    if (!file) { response.writeHead(404).end(); return; }
    try {
      const bytes = await readFile(path.join(dist, file));
      const type = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css" }[path.extname(file)];
      response.writeHead(200, { "Content-Type": type || "application/octet-stream" }).end(bytes);
    } catch { response.writeHead(404).end(); }
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(() => { server.closeAllConnections(); server.close(); });
  const origin = "http://127.0.0.1:" + server.address().port;
  const browser = await chromium.launch({ headless: true });
  t.after(() => browser.close());
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 }, serviceWorkers: "block" });
  const page = await context.newPage();
  page.setDefaultTimeout(4500);
  let releaseFirst, reachedFirst;
  const firstSent = new Promise(resolve => { reachedFirst = resolve; });
  const pending = new Promise(resolve => { releaseFirst = resolve; });
  let reads = 0;
  await context.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname === "/api/auth/me") return route.fulfill({ json: { tenant_id: "t", id: "u", name: "测试人员" } });
    if (url.pathname === "/api/platform/v1/ai/workspace") {
      reads += 1;
      if (reads === 1) {
        reachedFirst(); await pending;
        return route.fulfill({ status: 503, json: { error: { message: "目录暂时不可用" } } });
      }
      if (reads === 2) return route.fulfill({ json: { assistants: [], sessions: [] } });
      return route.fulfill({ json: reads === 3 ? directory : {
        ...directory, grants: [{ id: "old", name: "已撤销", revoked: true }],
      } });
    }
    if (url.pathname.startsWith("/api/")) return route.fulfill({ json: { items: [] } });
    return route.continue();
  });
  await page.goto(origin + "/assistant/");
  await firstSent;
  const primary = page.locator(".as-side-tools > button");
  const add = page.getByRole("button", { name: "创建助理", exact: true });
  await primary.waitFor();
  assert.equal(await primary.isDisabled(), true);
  assert.equal(await add.isDisabled(), true);
  assert.equal(await page.getByRole("button", { name: "创建第一位助理" }).count(), 0);
  releaseFirst();
  const retry = page.getByRole("button", { name: "重试读取助理目录" });
  await retry.waitFor();
  assert.equal(await add.isDisabled(), true);
  await retry.click();
  await page.getByRole("alert").filter({ hasText: "目录不完整" }).waitFor();
  await retry.click();
  await page.getByRole("button", { name: "创建第一位助理" }).click();
  assert.equal(await page.locator('select[name="grant_id"] option').count(), 2);
  assert.equal(await page.locator('select[name="provider_id"] option').count(), 2);
  await page.reload();
  await page.getByRole("button", { name: "创建第一位助理" }).click();
  assert.equal(await page.locator('select[name="grant_id"] option').count(), 1);
  assert.equal(await page.getByRole("button", { name: "保存助理" }).isDisabled(), true);
  await page.getByText("当前账户暂无有效的工具授权。", { exact:true }).waitFor();
  assert.equal(reads, 4);
});
