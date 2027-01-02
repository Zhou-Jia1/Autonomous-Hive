// Run with node --test. Optional HIVE_TEST_PYTHON, HIVE_TEST_WEB_DIST and PLAYWRIGHT_MODULE.
// The test always owns its loopback origin, disposable SQLite directory and browser session.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");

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
    sys.path.insert(0, str(Path.cwd()/"tests"))
    from test_platform_workflow_delivery import Office, approval, definition
    office = Office(Path(directory))
    with office.client:
        office.create(definition(approval([office.ids["alice"]])))
    app = create_app(Path(directory)/"oa", run_workers=False)
    while app.state.runtime.outbox.pump():
        pass
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    host, port = sock.getsockname()
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="error", access_log=False))
    worker = threading.Thread(target=serve_loopback, args=(server, sock), daemon=True)
    worker.start()
    while not server.started:
        assert worker.is_alive()
        time.sleep(0.01)
    print(str(port)+" "+office.path.split("/")[-1], flush=True)
    sys.stdin.readline()
    server.should_exit = True
    worker.join(timeout=10)
    assert not worker.is_alive()
`;

test("真实账号读取已投递审批动态和历史版本", { timeout: 85000 }, async (t) => {
  const root = path.resolve(__dirname, "../..");
  const dist = process.env.HIVE_TEST_WEB_DIST || path.join(root, "web/dist");

  const server = spawn(process.env.HIVE_TEST_PYTHON || "python", ["-B", "-X", "utf8", "-c", serve, dist], {
    cwd: root, windowsHide: true, env: { ...process.env, PYTHONPATH: root }, stdio: ["pipe", "pipe", "inherit"],
  });
  const exited = once(server, "exit");
  let browser;
  t.after(async () => {
    await closeFixture(browser, server);
    const [code] = await exited;
    assert.equal(code, 0);
  });

  const lines = createInterface({ input: server.stdout });
  const info = String(await Promise.race([once(lines, "line").then(([value]) => value), exited.then(() => 0)]));
  const [portText, notice] = info.split(" ");
  const port = Number(portText);
  assert.ok(Number.isInteger(port) && port > 0);
  const origin = "http://127.0.0.1:" + port;
  browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1366, height: 900 }, serviceWorkers: "block" });
  page.setDefaultTimeout(12000);
  const errors = [];
  page.on("pageerror", err => errors.push(err.message));
  page.on("response", resp => {
    if (/\/(activity|notices)\//.test(resp.url()) && resp.status() >= 400)
      errors.push(resp.url() + " " + resp.status());
  });
  const button = name => page.getByRole("button", { name, exact: true });
  await page.goto(origin + "/legacy/platform.html");
  await button("登录协同平台").waitFor();
  await page.getByLabel("邮箱").fill("writer@office.test");
  await page.getByLabel("密码").fill("office password long");
  await button("登录协同平台").click();
  await page.locator(".topbar .who").waitFor();
  await page.evaluate(id => { location.hash = "#/r/oa.notice/" + id; }, notice);
  await page.getByText("变更历史", { exact: true }).click();
  await page.getByText("审批流程已发起", { exact: true }).waitFor();
  await page.getByText("版本 2", { exact: true }).waitFor();
  const activity = page.getByRole("region", { name: "业务动态" });
  assert.match(await activity.innerText(), /创建单据/);
  const fresh = page.waitForResponse(r => r.url().includes("/activity/") && r.status() === 200);
  await button("刷新动态").click();
  await fresh;
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByText("审批流程已发起", { exact: true }).waitFor();
  assert.ok(await activity.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
  assert.deepEqual(errors, []);
});
