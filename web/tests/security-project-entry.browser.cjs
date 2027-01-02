const assert = require("node:assert/strict");
const path = require("node:path");
const test = require("node:test");
const { build } = require("esbuild");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

test("a late workspace refresh keeps the new project open; saved drafts are visible from home and the picker", async t => {
  const bundle = await build({
    stdin: { contents: `import { createRoot } from "react-dom/client";
      import { SecurityApp } from "./src/security/SecurityApp";
      createRoot(document.getElementById("root")).render(<SecurityApp/>);`,
      resolveDir: path.resolve(__dirname, ".."), loader: "tsx" },
    bundle: true, write: false, jsx: "automatic", loader: { ".css": "empty" },
    define: { "process.env.NODE_ENV": '"production"' },
  });
  const browser = await chromium.launch();
  t.after(() => browser.close());
  const page = await browser.newPage(), origin = "http://localhost:61234";
  let catalogReads = 0, saved = null, releaseRefresh, refreshStarted;
  const started = new Promise(resolve => { refreshStarted = resolve; });
  const hold = new Promise(resolve => { releaseRefresh = resolve; });
  const unexpected = [], errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (url.origin === origin) {
      if (url.pathname === "/") return route.fulfill({ contentType: "text/html", body: '<div id="root"></div><script src="/entry.js"></script>' });
      if (url.pathname === "/entry.js") return route.fulfill({ contentType: "text/javascript", body: bundle.outputFiles[0].text });
      if (url.pathname === "/api/auth/me") return route.fulfill({ json: { id: "owner", tenant_id: "team" } });
      if (url.pathname === "/api/platform/v1/security/workspace") {
        if (++catalogReads === 2) { refreshStarted(); await hold; }
        return route.fulfill({ json: { projects: [], providers: [], grants: [] } });
      }
      if (url.pathname === "/api/platform/v1/security/project-drafts") {
        if (route.request().method() === "POST") {
          saved = { ...route.request().postDataJSON(), id: "private-draft-id", status: "draft", name: "文档检查",
            version: 1, updated_at: "2026-01-01T00:00:00Z", input_review: { mode: "offline", status: "empty", network_requests: 0, targets: [] } };
          return route.fulfill({ status: 201, json: saved });
        }
        return route.fulfill({ json: { items: saved ? [saved] : [] } });
      }
    }
    unexpected.push(url.pathname);
    return route.abort();
  });
  await page.goto(origin);
  await page.getByText("工作区已就绪", { exact: true }).waitFor();
  await page.getByRole("button", { name: "刷新安全工作区" }).click();
  await started;
  await page.getByRole("button", { name: "新建项目", exact: true }).click();
  const dialog = page.getByRole("dialog"), goal = dialog.getByLabel("测试目标与交付要求");
  await goal.fill("检查文档的配置");
  releaseRefresh();
  await page.waitForFunction(() => !document.querySelector('button[aria-label="刷新安全工作区"]').disabled);
  assert.equal(await goal.inputValue(), "检查文档的配置");
  await dialog.getByRole("button", { name: "保存并检查配置" }).click();
  await dialog.getByText("草稿已保存，尚未启动测试").waitFor();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "打开草稿：文档检查" }).click();
  assert.equal(await goal.inputValue(), saved.description);
  await page.keyboard.press("Escape");
  await page.reload();
  const picker = page.locator("#security-project");
  await picker.locator('option[value="draft:private-draft-id"]').waitFor({ state: "attached" });
  await picker.selectOption("draft:private-draft-id");
  assert.equal(await goal.inputValue(), saved.description);
  assert.deepEqual(unexpected, []);
  assert.deepEqual(errors, []);
});
