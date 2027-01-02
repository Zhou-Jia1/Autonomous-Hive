// Run with node --test. Optional HIVE_TEST_PYTHON, HIVE_TEST_WEB_DIST and PLAYWRIGHT_MODULE.
// The test always owns its loopback origin, disposable SQLite directory and browser session.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { randomUUID } = require("node:crypto");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const path = require("node:path");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const { serveLoopback, closeFixture } = require("./loopback-fixture.cjs");

const serve = `
${serveLoopback}
import os, socket, sys, tempfile, threading, time
from pathlib import Path
for key in list(os.environ):
    if key.startswith("HIVE_"):
        del os.environ[key]
os.environ["HIVE_WEB_DIR"] = sys.argv[1]
assert (Path(sys.argv[1])/"platform.html").is_file()
import uvicorn
from hive.api import create_app
with tempfile.TemporaryDirectory(prefix="platform-account-") as directory:
    app = create_app(Path(directory), run_workers=False)
    password = sys.stdin.readline().strip()
    auth = app.state.auth
    admin, _ = auth.register("admin@browser.invalid", password, "登录测试管理员")
    auth.register("member@browser.invalid", password, "未任职员工", invite_token=auth.invite(admin))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    host, port = sock.getsockname()
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="error", access_log=False))
    worker = threading.Thread(target=serve_loopback, args=(server, sock), daemon=True)
    worker.start()
    while not server.started:
        assert worker.is_alive()
        time.sleep(0.01)
    print(port, flush=True)
    sys.stdin.readline()
    server.should_exit = True
    worker.join(timeout=10)
    assert not worker.is_alive()
`;

test("真实账号会话、组织初始化与演示身份隔离", { timeout: 85000 }, async (t) => {
  const root = path.resolve(__dirname, "../..");
  const dist = process.env.HIVE_TEST_WEB_DIST || path.join(root, "web/dist");
  const pass = randomUUID();
  const server = spawn(process.env.HIVE_TEST_PYTHON || "python", ["-B", "-X", "utf8", "-c", serve, dist], {
    cwd: root, windowsHide: true, env: { ...process.env, PYTHONPATH: root }, stdio: ["pipe", "pipe", "inherit"],
  });
  const exited = once(server, "exit");
  let browser;
  t.after(async () => {
    // Stop browser polls before asking Uvicorn to drain its live connections.
    await closeFixture(browser, server);
    const [code] = await exited;
    assert.equal(code, 0);
  });
  server.stdin.write(pass + "\n");
  const lines = createInterface({ input: server.stdout });
  const port = Number(await Promise.race([once(lines, "line").then(([value]) => value), exited.then(() => 0)]));
  assert.ok(Number.isInteger(port) && port > 0);
  const origin = "http://127.0.0.1:" + port;
  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1366, height: 900 }, serviceWorkers: "block" });
  const page = await context.newPage();
  page.setDefaultTimeout(9000);
  const errors = [], requests = [];
  const scripts = new Set();
  page.on("pageerror", (error) => errors.push(error.message));
  let wrongAssignment = false;
  await context.route("**/*", async (route) => {
    const request = route.request(), url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname.endsWith(".js")) scripts.add(url.pathname.split("/").pop());
    if (url.pathname.startsWith("/api/")) {
      const headers = request.headers();
      requests.push({ path: url.pathname, user: headers["x-expected-user-id"], assignment: headers["x-assignment-id"] });
    }
    if (wrongAssignment && url.pathname === "/api/platform/v1/me") {
      const response = await route.fetch();
      const data = await response.json();
      data.context.assignment_id = "different-assignment";
      return route.fulfill({ response, json: data });
    }
    return route.continue();
  });
  const button = (name) => page.getByRole("button", { name, exact: true });
  const login = async (email, password = pass) => {
    await page.getByLabel("邮箱").fill(email);
    await page.getByLabel("密码").fill(password);
    await button("登录协同平台").click();
  };
  const platform = origin + "/legacy/platform.html";
  const bootstrap = () => requests.filter((item) => item.path.endsWith("/org/bootstrap"));
  await page.goto(platform);
  await button("登录协同平台").waitFor();
  assert.equal(await page.locator("button.card.hoverable").count(), 0);
  assert.ok(requests.length >= 1);
  assert.deepEqual([...new Set(requests.map(item => item.path))], ["/api/platform/v1/session/status"]);
  const probes = requests.length;
  await button("切换到演示模式").click();
  await page.locator("button.card.hoverable").first().waitFor();
  assert.equal(requests.length, probes);
  assert.ok(![...scripts].some(file => /^(Shell|browser-demo|RecordOperations)-/.test(file)));
  await button("使用真实账号").click();
  await login("admin@browser.invalid", randomUUID());
  await page.getByRole("alert").filter({ hasText: "邮箱或密码有误" }).waitFor();
  await login("admin@browser.invalid");
  await page.getByLabel("公司全称").waitFor();
  assert.equal(bootstrap().length, 0);
  await page.getByLabel("公司全称").fill("隔离验证公司");
  await button("创建公司并进入平台").click();
  const who = page.locator(".topbar .who");
  await who.waitFor();
  await page.locator("#main h1").filter({ hasText: "登录测试管理员" }).waitFor();
  assert.equal(await page.locator("#main .page-head").getByText("契约模拟", { exact: true }).count(), 0);
  await page.getByText("实时业务", { exact: true }).first().waitFor();
  assert.match(await who.innerText(), /登录测试管理员/);
  assert.equal(bootstrap().length, 1);
  const read = requests.find((item) => item.path === "/api/platform/v1/me");
  assert.ok(read.assignment && read.user);
  assert.equal(bootstrap()[0].user, read.user);
  assert.ok(!await page.evaluate((password) => JSON.stringify(localStorage).includes(password), pass));
  assert.ok(!await page.evaluate(() => Object.keys(localStorage).some((key) => key.startsWith("hy-platform-me:"))));
  await page.goto(platform + "?as=u-admin");
  await who.waitFor();
  assert.match(await who.innerText(), /登录测试管理员/);
  await page.evaluate(({ user, assignment }) => {
    localStorage.setItem("hy-platform-session", JSON.stringify({ user_id: user, assignment_id: assignment }));
    localStorage.setItem("hy-platform-me:" + user + ":" + assignment, JSON.stringify({ user: { id: user } }));
    const settings = JSON.parse(localStorage.getItem("hy-platform-client"));
    localStorage.setItem("hy-platform-client", JSON.stringify({ ...settings, forceOffline: true }));
  }, read);
  await page.reload();
  await page.getByRole("alert").filter({ hasText: "网络不可用" }).waitFor();
  assert.equal(await who.count(), 0);
  await page.evaluate(() => {
    const settings = JSON.parse(localStorage.getItem("hy-platform-client"));
    localStorage.setItem("hy-platform-client", JSON.stringify({ ...settings, forceOffline: false }));
    localStorage.removeItem("hy-platform-session");
  });
  await page.reload();
  await who.waitFor();
  await context.clearCookies();
  await page.reload();
  await button("登录协同平台").waitFor();
  assert.equal(await who.count(), 0);
  await login("admin@browser.invalid");
  await who.waitFor();
  wrongAssignment = true;
  await page.reload();
  await page.getByText(/登录账号、组织或岗位已变动/).waitFor();
  assert.equal(await who.count(), 0);
  wrongAssignment = false;
  await button("重新检查会话").click();
  await who.waitFor();
  await who.click();
  await button("切换演示身份 / 退出").click();
  await button("登录协同平台").waitFor();
  assert.ok(!(await context.cookies()).some((cookie) => cookie.name === "hive_session"));
  assert.equal(await page.evaluate(() => Object.keys(sessionStorage).some((key) => key.startsWith("hy-platform-assignment:"))), false);
  await login("member@browser.invalid");
  await page.getByText(/当前账号尚无有效任职/).waitFor();
  assert.equal(await page.getByLabel("公司全称").count(), 0);
  assert.equal(bootstrap().length, 1);
  await button("退出账号").click();
  await button("登录协同平台").waitFor();
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
  await page.goto(platform);
  await button("切换到演示模式").waitFor();
  assert.equal(await page.evaluate(() => localStorage.getItem("hy-platform-contract-db")), null);
  assert.ok(![...scripts].some(file => file.startsWith("browser-demo-")));
  await button("切换到演示模式").click();
  await page.locator("button.card.hoverable").first().click();
  await page.locator(".topbar").waitFor();
  assert.ok([...scripts].some(file => file.startsWith("browser-demo-")));
  assert.ok(!requests.some((item) => item.path.endsWith("/session/personas")));
  await page.setViewportSize({ width: 1366, height: 900 });
  await page.goto(origin + "/enterprise/");
  await page.getByLabel("邮箱").fill("admin@browser.invalid");
  await page.getByLabel("密码").fill(pass);
  await button("登录企业工作台").click();
  const nav = page.getByRole("navigation", { name: "企业工作台导航" });
  await nav.waitFor();
  assert.ok(![...scripts].some(file => /^(RecordOperations|WorkforceWorkbench|WorkViewsEntry|ToolBridgePanel|SupplierWorkbench)-/.test(file)));
  for (const [label, selector, chunk] of [
    ["人员材料与审批", "h2:has-text('人员材料与审批')", "WorkforceWorkbench"],
    ["供应商工作台", "h2:has-text('供应商工作台')", "SupplierWorkbench"],
    ["AI 业务工作台", ".tb-workbench", "ToolBridgePanel"],
    ["事项与通知", "h2:has-text('把需要处理的事放在一起')", "WorkViewsEntry"],
  ]) {
    await nav.getByRole("button", { name: label, exact: true }).click();
    await page.locator(selector).first().waitFor();
    assert.ok([...scripts].some(file => file.startsWith(chunk + "-")), chunk);
  }
  assert.ok(![...scripts].some(file => file.startsWith("RecordOperations-")));
  // This fixture owns an empty loopback tenant. Populate only this tenant,
  // through the same login cookie used by the enterprise workspace.
  const install = await page.request.post(origin + "/api/enterprise/apps/contracts/install");
  assert.ok(install.ok(), String(install.status()));
  const record = await page.request.post(origin + "/api/enterprise/records", { data: {
    object_key: "contract", title: "工作台分包验收合同", scope: "team", idempotency_key: randomUUID(),
    values: { counterparty: "测试企业", amount: "0", currency: "CNY", terms: "验收记录" },
  } });
  assert.ok(record.ok(), String(record.status()));
  await page.reload();
  await nav.getByRole("button", { name: "业务记录" }).click();
  await button("工作台分包验收合同").click();
  await page.getByRole("region", { name: "合同履约与本地应收核对" }).waitFor();
  assert.ok([...scripts].some(file => file.startsWith("RecordOperations-")));
  // A replaced chunk must not blank the entire application.
  const showDesigner = async () => {
    await nav.getByRole("button", { name: "业务应用" }).click();
    await button("自定义业务对象 / 发布版本").click();
  };
  const unavailable = "**/assets/SchemaDesigner-*.js";
  await page.route(unavailable, r => r.abort());
  await showDesigner();
  await page.getByRole("alert").filter({ hasText: "编辑表单未能打开" }).waitFor();
  assert.equal(await nav.isVisible(), true);
  await page.unroute(unavailable);
  await button("重新加载页面").click();
  await page.waitForLoadState("domcontentloaded");
  await showDesigner();
  await page.getByLabel("对象设计模式").waitFor();
  assert.deepEqual(errors, []);
});
