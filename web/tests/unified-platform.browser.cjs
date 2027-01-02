// Run after building both UIs. All backend state belongs to this test.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { randomUUID } = require("node:crypto");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const { mkdir } = require("node:fs/promises");
const path = require("node:path");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const { serveLoopback, closeFixture } = require("./loopback-fixture.cjs");

const serve = `
${serveLoopback}
import os, socket, sys, tempfile, threading, time
from pathlib import Path
for key in list(os.environ):
    if key.startswith(("HIVE_", "OPENAI_", "ANTHROPIC_")):
        del os.environ[key]
os.environ["HIVE_WEB_DIR"], os.environ["HIVE_CONSOLE_DIR"] = sys.argv[1:]
assert (Path(sys.argv[1]) / "platform.html").is_file()
assert (Path(sys.argv[2]) / "zh" / "index.html").is_file()
import uvicorn
from hive.api import create_app
with tempfile.TemporaryDirectory(prefix="hive-ui-") as directory:
    app = create_app(Path(directory), run_workers=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host, port = sock.getsockname()
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, access_log=False, log_level="error"))
        worker = threading.Thread(target=serve_loopback, args=(server, sock), daemon=True)
        worker.start()
        while not server.started:
            assert worker.is_alive()
            time.sleep(.01)
        print(port, flush=True)
        sys.stdin.readline()
        server.should_exit = True
        worker.join(timeout=15)
        assert not worker.is_alive()
`;

test("both consoles open the same applications with a real, isolated session", {timeout: 180000}, async t => {
  const root = path.resolve(__dirname, "../..");
  const server = spawn(process.env.HIVE_TEST_PYTHON || "python", [
    "-B", "-X", "utf8", "-c", serve, process.env.HIVE_TEST_WEB_DIST || path.join(root, "web/dist"),
    process.env.HIVE_TEST_CONSOLE_DIST || path.join(root, "console/dist-hive"),
  ], {cwd: root, windowsHide: true, env: {...process.env, PYTHONPATH: root}, stdio: ["pipe", "pipe", "inherit"]});
  const exited = once(server, "exit");
  let browser;
  t.after(async () => {
    await closeFixture(browser, server);
    assert.equal((await exited)[0], 0);
  });
  const lines = createInterface({ input: server.stdout });
  const port = Number(await Promise.race([once(lines, "line").then(([value]) => value), exited.then(() => 0)]));
  assert.ok(Number.isInteger(port) && port > 0);
  const origin = "http://127.0.0.1:" + port;
  const evidence = process.env.HIVE_BROWSER_EVIDENCE;
  if (evidence) await mkdir(evidence,{recursive:true});
  browser = await chromium.launch({headless:true});
  const context = await browser.newContext({viewport:{width:1440,height:960},serviceWorkers:"block"});
  const issues = [];
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  page.on("pageerror", error => issues.push(error.message));
  page.on("response", response => {
    const url = new URL(response.url());
    if (response.status() >= 500 || (response.status() >= 400 && !url.pathname.startsWith("/api/"))) {
      issues.push([url.pathname, response.status()]);
    }
  });
  await context.route("**/*", route => {
    const u = new URL(route.request().url());
    if (u.origin === origin) return route.continue();
    issues.push(["external request", u.origin, route.request().resourceType()]);
    return route.abort();
  });
  const visit = async (uri) => {
    const response = await page.goto(origin + uri, {waitUntil: "domcontentloaded"});
    assert.ok(response.ok(), uri);
    await page.waitForFunction(() => document.body.innerText.trim().length >= 15);
    await page.evaluate(() => document.fonts.ready);
  };
  const shot = async name => {
    if (name.startsWith("assistant")) {
      await page.waitForFunction(() => {
        const entry = document.querySelector(".as-side-tools .as-primary");
        return entry && !entry.disabled && /创建第一位助理|新建会话/.test(entry.textContent);
      });
    } else if (name.startsWith("security")) {
      await page.waitForFunction(() => {
        const refresh = document.querySelector('button[aria-label="刷新安全工作区"]');
        return refresh && !refresh.disabled && document.body.innerText.includes("新建");
      });
    } else if (name.startsWith("operations")) {
      await page.locator("#main h1").filter({hasText:"Alex"}).waitFor();
      await page.waitForFunction(() => !document.querySelector("#main .skeleton"));
    }
    await page.waitForTimeout(900);
    if (evidence) await page.screenshot({path:path.join(evidence,name+".jpg"),quality:87,animations:"disabled"});
    const width = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    console.log(name, await page.title(), "horizontal overflow", width);
    assert.ok(width <= 1, name);
  };
  await visit("/");
  assert.equal(new URL(page.url()).pathname,"/console/");
  const signUp = await context.request.post(origin+"/api/auth/register",{data:{
    email:"demo@workspace.invalid", password:randomUUID(), name:"Alex", team_name:"Studio"
  }});
  assert.ok(signUp.ok(), "register a local workspace");
  await visit("/platform/");
  await page.getByLabel("公司全称").fill("示例工作室");
  await page.getByRole("button",{name:"创建公司并进入平台"}).click();
  await page.locator("#main h1").filter({hasText:"Alex"}).waitFor();
  await shot("operations");
  const expected = [
    ["/assistant/","assistant"],["/work-screen/","screen"],["/legacy/","workspace"],
    ["/report/","reports"],["/platform/","operations"],["/enterprise","business"],
    ["/legacy/coding.html","coding"],["/security/","security"],
  ];
  const chinese = ["/assistant/","/legacy/zh-work-screen.html","/legacy/zh-index.html",
    "/legacy/zh-report.html","/platform/","/enterprise","/legacy/zh-coding.html","/security/"];
  for (const zh of [false,true]) {
    const suffix = zh ? "-zh" : "";
    await visit(zh ? "/console/zh/" : "/console/");
    const apps = page.getByRole("button",{name:zh?"全部应用":"Apps", exact:true});
    await apps.first().waitFor();
    await page.waitForTimeout(700);
    await apps.first().click();
    const panel = page.getByRole("dialog", {name:zh?"蜂巢应用":"Hive apps"});
    await panel.waitFor();
    const entries = await panel.locator("nav a").evaluateAll(nodes => nodes.map(a=>a.getAttribute("href")));
    assert.deepEqual(entries, zh?chinese:expected.map(([url])=>url));
    await shot("apps"+suffix);
    for (const [i,url] of entries.entries()) {
      if ((zh && expected[i][0]===url) || url==="/platform/") continue;
      await visit(url);
      assert.match(await page.title(), [
        /数字助理/, /Work screen|工作大屏/, /Workspace|自主工作空间/, /Task reports|任务报告/,
        /协同平台/, /企业协同工作台/, /Parallel coding|并行编码/, /安全测试/,
      ][i]);
      await shot(expected[i][1]+suffix);
    }
  }
  await page.setViewportSize({width:390,height:844});
  for (const [url,label] of [["/console/","apps-phone"],["/assistant/","assistant-phone"],["/platform/","operations-phone"],["/security/","security-phone"]]) {
    await visit(url);
    if (label==="apps-phone") {
      await page.getByRole("button",{name:"Apps",exact:true}).first().click();
      await page.locator(".hive-picker[open]").waitFor();
    }
    await shot(label);
  }
  assert.deepEqual(issues,[]);
});
