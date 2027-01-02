// Real UI, signed receiver, HTTP backend and SQLite data all belong to this test.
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
import json, os, socket, sys, tempfile, threading, time, sqlite3
from pathlib import Path
from contextlib import closing
import httpx, uvicorn
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
for key in list(os.environ):
    if key.startswith("HIVE_"):
        del os.environ[key]
os.environ["HIVE_WEB_DIR"] = sys.argv[1]
assert (Path(sys.argv[1]) / "platform.html").is_file()
sys.path.insert(0, str(Path.cwd() / "tests"))
from hive.api import create_app
from test_platform_receivables import book
from test_platform_payables import company, receive, statement, today
import test_platform_sales_costs as costs
import test_platform_return_credits as credit_cases
import test_platform_advances as advance_cases
from test_platform_external import customer
from scripts.receive_business_events import public_key, run_once
from scripts.partner_record import queue_in_transaction
from test_partner_record import original
procurement = sys.argv[2] == "purchase"
fixture = {"purchase": company, "sales": book, "costs": costs.cost_company, "credit": credit_cases.credit_company,
           "advance": credit_cases.credit_company}[sys.argv[2]]
with tempfile.TemporaryDirectory(prefix="business-ui-") as directory, fixture(Path(directory)) as co:
    key = Ed25519PrivateKey.generate()
    if sys.argv[2] == "advance":
        cash, issued, _, _ = advance_cases.prepare(co)
        co.action("writer", credit_cases.VOUCHERS, co.voucher, "cancel", reason="无需手工补记")
        data = {"receipt":cash["id"], "invoice":issued["id"], "invoiceCode":issued["code"],
                "period":co.month["id"]}
    elif sys.argv[2] == "credit":
        delivered, issued = credit_cases.sale(co)
        collected = credit_cases.collect(co, issued, "12", "IN-12")
        received = credit_cases.intake(co, delivered)
        debit = credit_cases.statement(co, "OUT-UI-3", "3")
        co.action("writer", credit_cases.VOUCHERS, co.voucher, "cancel", reason="无需手工补记")
        data = {"returned":received["id"], "invoice":issued["id"], "receipt":collected["id"],
                "bank":debit["id"], "period":co.month["id"]}
    elif sys.argv[2] == "costs":
        invoice = costs.receipt(co, "5", "2.5", "COST-FIXTURE-01")
        costs.post(co, costs.generated(co, costs.AP, invoice))
        ship = costs.deliver(co, costs.order(co, ("4", "6")))
        costs.returned(co, ship, disposition="scrap")
        data = {"period":co.month["code"], "cost":co.expense, "loss":co.loss, "shipment":ship["code"]}
    elif procurement:
        order, receipt = receive(co)
        bank = statement(co, "TX-SEPARATE-2", "33.90")
        data = {"po":order["id"], "bank":bank["id"], "day":today()}
    else:
        data = {"voucher":co.voucher["id"], "order":co.sales_order["id"],
                "month":co.month["code"], "day":co.day.isoformat(),
                "accounts":co.rule["accounts"], "key":public_key(key)}
    app = create_app(Path(directory), run_workers=False)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    host, port = sock.getsockname()
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="error", access_log=False))
    worker = threading.Thread(target=serve_loopback, args=(server, sock), daemon=True)
    worker.start()
    while not server.started:
        assert worker.is_alive()
        time.sleep(.02)
    print(json.dumps({"port": port, **data}), flush=True)
    try:
        for line in sys.stdin:
            receiver = line.strip()
            assert len(receiver) == 32 and receiver.isalnum()
            customer(co, "新事件")
            headers = {"Authorization": "Bearer " + co.tokens["receiver"]}
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", headers=headers, trust_env=False) as partner:
                with closing(sqlite3.connect(Path(directory) / "partner.sqlite")) as db:
                    assert run_once(partner, receiver, db, key, project=True) == {"claimed": 1, "confirmed": 1, "results_confirmed": 1}
                    assert db.execute("SELECT COUNT(*) FROM inbox").fetchone()[0] == 1
                    for name in ("外部处理", "处理拒绝", "未回传"):
                        customer(co, name)
                    assert run_once(partner, receiver, db, key) == {"claimed": 3, "confirmed": 3}
                    material = Path(directory) / "private-material.txt"
                    material.write_bytes(b"local-receipt-private")
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        for i, outcome in ((1, "applied"), (2, "rejected")):
                            record = original(db, f"private-number-{i}", material, i)
                            queue_in_transaction(db, key, {**record, "outcome": outcome})
                    assert run_once(partner, receiver, db, key)["results_confirmed"] == 2
            print("confirmed", flush=True)
    finally:
        server.should_exit = True
        worker.join(timeout=10)
        assert not worker.is_alive()
`;

async function workspace(t, scenario) {
  const root = path.resolve(__dirname, "../..");
  const dist = process.env.HIVE_TEST_WEB_DIST || path.join(root, "web/dist");
  const server = spawn(process.env.HIVE_TEST_PYTHON || "python", ["-B", "-X", "utf8", "-c", serve, dist, scenario], {
    cwd: root, windowsHide: true, env: { ...process.env, PYTHONPATH: root }, stdio: ["pipe", "pipe", "inherit"],
  });
  const exited = once(server, "exit");
  let browser;
  t.after(async () => {
    await closeFixture(browser, server);
    assert.equal((await exited)[0], 0);
  });
  const lines = createInterface({ input: server.stdout });
  const read = () => Promise.race([once(lines, "line").then(([line]) => line), exited.then(() => { throw new Error("Test service stopped"); })]);
  const fixture = JSON.parse(await read());
  const origin = "http://127.0.0.1:" + fixture.port;
  browser = await chromium.launch({ headless: true });
  const errors = [];
  t.after(() => { if (errors.length) t.diagnostic(JSON.stringify(errors)); });
  const login = async (name, route, mobile = false) => {
    const page = await browser.newPage({ viewport: mobile ? { width: 390, height: 844 } : { width: 1366, height: 900 }, serviceWorkers: "block" });
    page.setDefaultTimeout(9000);
    await page.route("**/*", r => new URL(r.request().url()).origin === origin ? r.continue() : r.abort());
    page.on("pageerror", err => errors.push(err.stack || err.message));
    page.on("dialog", async dialog => { errors.push("Unexpected dialog: " + dialog.message()); await dialog.dismiss(); });
    page.on("console", msg => {
      if (msg.type() === "error" && !msg.text().startsWith("Failed to load resource")) t.diagnostic(msg.text().slice(0, 500));
    });
    page.on("response", r => {
      const p = new URL(r.url()).pathname;
      if (p === "/api/platform/v1/session/status" && r.status() === 401) return; // signed-out bootstrap
      if (p.startsWith("/api/platform/v1/") && r.status() >= 400) errors.push(p + " " + r.status());
    });
    await page.goto(origin + "/legacy/platform.html");
    await button(page, "登录协同平台").waitFor();
    await page.getByLabel("邮箱").fill(name + "@purchase.test");
    await page.getByLabel("密码").fill("fixture-password-long");
    await button(page, "登录协同平台").click();
    await page.locator(".topbar .who").waitFor({ state: "attached" });
    await go(page, route);
    return page;
  };
  const go = (page, hash) => page.evaluate(h => { location.hash = h; }, hash);
  const button = (el, name) => el.getByRole("button", { name, exact: true });
  const capture = async (page, name) => {
    if (process.env.HIVE_BROWSER_EVIDENCE) {
      await page.screenshot({ path: path.join(process.env.HIVE_BROWSER_EVIDENCE, name + ".png"), animations: "disabled" });
    }
  };
  const success = async (page, suffix, fn) => {
    const response = page.waitForResponse(r => new URL(r.url()).pathname.endsWith(suffix) && r.request().method() !== "GET");
    await fn();
    const r = await response;
    const body = await r.json();
    assert.ok(r.ok(), JSON.stringify(body.error));
    return body;
  };
  const confirm = async (page, label, reason) => {
    await button(page, label).click();
    const dialog = page.getByRole("dialog").last();
    if (reason) await dialog.locator("textarea").fill(reason);
    await button(dialog, label).click();
  };
  return { fixture, login, go, button, capture, success, confirm, errors, server, read };
}

test("真实业务工作台 · 跨岗审核过账、履约签收与外部回执", { timeout: 165000 }, async t => {
  const { fixture, login, go, button, capture, success, confirm, errors, server, read } = await workspace(t, "sales");
  const voucher = "#/r/fin.voucher/" + fixture.voucher;
  const writer = await login("writer", "#/m/fin/voucher");
  await writer.locator("tbody .link").first().waitFor();
  await go(writer, voucher);
  const submitted = await success(writer, "/actions/submit", () => button(writer, "提交审核").click());
  assert.equal(submitted.state, "pending_approval");
  await writer.close();
  const director = await login("director", "#/inbox");
  const accepted = await success(director, "/decision", () => confirm(director, "批准"));
  assert.ok(accepted);
  await go(director, "#/m/fin/ledger");
  await button(director, "销售记账规则").click();
  const rules = director.getByRole("dialog", { name: "销售记账规则" });
  await rules.getByLabel("启用本公司记账规则").check();
  await rules.locator("#order-tax-rate").fill("13");
  for (const [role, id] of Object.entries(fixture.accounts)) {
    await rules.locator("#posting-" + role).selectOption(id);
  }
  await capture(director, "posting-rules");
  const published = await success(director, "/finance/sales-posting", () => button(rules, "保存规则").click());
  assert.equal(published.version, 1);
  await director.close();
  const poster = await login("poster", voucher);
  const posted = await success(poster, "/actions/post", () => confirm(poster, "过账"));
  assert.equal(posted.state, "posted");
  await go(poster, "#/m/fin/ledger");
  await poster.getByText("借贷平衡", { exact: true }).waitFor();
  await poster.getByLabel("期间", { exact: true }).selectOption(fixture.month);
  const journal = poster.waitForResponse(r => r.url().includes("/finance/ledger?"));
  await poster.locator("td.mono", { hasText: "1001" }).click();
  const journalResponse = await journal;
  assert.ok(journalResponse.ok(), await journalResponse.text());
  const ledger = await journalResponse.json();
  assert.equal(ledger[0]?.summary, "入账", JSON.stringify(ledger));
  const query = new URL(journalResponse.url()).searchParams;
  assert.equal(query.get("period"), fixture.month);
  assert.ok(query.get("company"));
  const detail = poster.getByRole("dialog", { name: /明细账/ });
  await detail.getByText("入账", { exact: true }).waitFor().catch(async error => {
    await capture(poster, "ledger-failure");
    t.diagnostic((await poster.locator("body").innerText()).slice(-500));
    throw error;
  });
  assert.match(await detail.innerText(), /10\.05/);
  await capture(poster, "ledger");
  await poster.close();

  const ship = await login("dispatch", "#/r/erp.sales_order/" + fixture.order);
  const source = await success(ship, "/actions/ship", () => button(ship, "生成发货单").click());
  const id = source.links.find(link => link.entity === "erp.delivery").id;
  await ship.waitForURL(url => url.hash === "#/r/erp.delivery/" + id);
  await button(ship, "编辑").click();
  const form = ship.getByRole("dialog").last();
  const carrier = form.locator("#f-carrier");
  if (await carrier.evaluate(el => el.tagName === "SELECT")) await carrier.selectOption("self");
  else await carrier.fill("self");
  await success(ship, "/erp/deliveries/" + id, () => button(form, "保存修改").click());
  await form.waitFor({ state: "detached" });
  const pick = await success(ship, "/actions/pick", () => button(ship, "拣货确认").click());
  assert.equal(pick.state, "picked");
  const shipped = await success(ship, "/actions/ship", () => confirm(ship, "确认发运（扣减库存）"));
  assert.equal(shipped.state, "shipped");
  const delivered = await success(ship, "/actions/deliver", () => confirm(ship, "客户签收", "签收凭据 A0001"));
  assert.equal(delivered.state, "delivered");
  await ship.reload();
  await ship.getByText("已签收", { exact: true }).first().waitFor();
  await capture(ship, "shipment");
  await ship.close();

  const credit = await login("credit", "#/r/erp.sales_order/" + fixture.order);
  const billed = await success(credit, "/actions/invoice", () => button(credit, "生成销售发票").click());
  const invoice = billed.links.find(link => link.entity === "fin.ar_invoice");
  await credit.waitForURL(url => url.hash === "#/r/fin.ar_invoice/" + invoice.id);
  const issued = await success(credit, "/actions/issue", () => confirm(credit, "登记内部应收"));
  assert.equal(issued.total, "18");
  await go(credit, "#/m/fin/ar-invoice");
  await button(credit, "应收账龄").click();
  const aging = credit.getByRole("dialog", { name: "应收账龄" });
  await aging.getByText("未收 18.00", { exact: true }).waitFor();
  await capture(credit, "aging");
  await aging.getByRole("link", { name: issued.code }).click();
  await button(credit, "登记收款").click();
  const cash = credit.getByRole("dialog").last();
  await cash.locator("#f-bank_ref").fill("BANK-UI-001");
  await cash.locator("#f-received_date").fill(fixture.day);
  await capture(credit, "payment");
  const draft = await success(credit, "/fin/receipts", () => button(cash, "创建收款单").click());
  await credit.waitForURL(url => url.hash === "#/r/fin.receipt/" + draft.id);
  const paid = await success(credit, "/actions/confirm", () => confirm(credit, "确认到账并核销"));
  assert.equal(paid.applied_amount, "18");
  await go(credit, "#/r/fin.ar_invoice/" + invoice.id);
  await credit.getByText("已结清", { exact: true }).first().waitFor();
  await capture(credit, "paid");
  await credit.close();

  const bank = await login("director", "#/m/fin/bank-statement");
  await button(bank, "导入银行流水").click();
  const bankDialog = bank.getByRole("dialog", { name: "导入银行流水" });
  const file = { name: "银行流水.csv", mimeType: "text/csv", buffer: Buffer.from(
    "流水号,日期,方向,金额,对方户名,摘要\r\nBANK-UI-001," + fixture.day + ",收入,18.00,测试客户,货款\r\n") };
  const statement = await success(bank, "/bank-statements/preview",
    () => bankDialog.getByLabel("选择流水文件").setInputFiles(file));
  assert.equal(statement.income, "18.00");
  await bankDialog.getByText("新增 1 条", { exact: true }).waitFor();
  await capture(bank, "bank-import");
  const imported = await success(bank, "/bank-statements/import", () => button(bankDialog, "确认导入").click());
  assert.equal(imported.new, 1);
  await bank.getByText("业务数据", { exact: true }).first().waitFor();
  assert.equal(await bank.getByText("契约模拟", { exact: true }).count(), 0);
  const exported = bank.waitForEvent("download");
  await button(bank, "导出").click();
  const bankCsv = await require("node:fs/promises").readFile(await (await exported).path(), "utf8");
  assert.ok(bankCsv.includes("BANK-UI-001") && bankCsv.includes("18") && bankCsv.includes("收入"));
  await bank.getByText("BANK-UI-001", { exact: true }).first().click();
  const match = await success(bank, "/actions/match", () => button(bank, "自动匹配").click());
  assert.equal(match.matched_ref, paid.code);
  await bank.getByText("已匹配", { exact: true }).first().waitFor();
  await capture(bank, "bank-matched");
  await button(bank, "更多").last().click();
  const print = await success(bank, "/print-preview", () => button(bank, "打印预览").click());
  assert.equal(print.items[0].matched_ref, paid.code);
  const paper = bank.getByRole("dialog", { name: "打印预览（1 张）" });
  await paper.getByText(paid.code, { exact: true }).waitFor();
  await capture(bank, "bank-print");
  await paper.getByText("关闭", { exact: true }).click();
  await paper.waitFor({ state: "hidden" });
  await bank.close();

  const receiver = await login("receiver", "#/m/ext/deliveries", true);
  await button(receiver, "登记接收方").click();
  const modal = receiver.getByRole("dialog").last();
  await modal.getByLabel("接收方名称").fill("签收验收");
  await modal.getByLabel("业务对象").selectOption("mdm.customer");
  await modal.getByLabel("接收方 Ed25519 公钥").fill(fixture.key);
  const peer = await success(receiver, "/integrations/receivers", () => button(modal, "保存接收方").click());
  const log = receiver.getByRole("region", { name: "交付记录" });
  await log.getByText("暂无新事件").waitFor();
  const signed = read();
  server.stdin.write(peer.id + "\n");
  assert.equal(await signed, "confirmed");
  await button(receiver, "刷新回执").click();
  await log.getByText("已签收 4", { exact: true }).waitFor();
  await log.getByText("索引已更新", { exact: true }).waitFor();
  await button(log, "签收后待回传 1").click();
  await log.getByText("未回传处理结果", { exact: true }).waitFor();
  assert.equal(await log.locator("tbody tr").count(), 1);
  await button(log, "接收方拒绝处理 1").click();
  await log.getByText("处理被拒绝", { exact: true }).waitFor();
  await button(log, "合作方已处理 1").click();
  await log.getByText("对方已处理", { exact: true }).waitFor();
  const partner = receiver.waitForEvent("download");
  await button(log, "下载凭据").click();
  const content = await require("node:fs/promises").readFile(await (await partner).path(), "utf8");
  assert.equal(JSON.parse(JSON.parse(content).application.statement).effect, "partner_record");
  assert.ok(!content.includes("local-receipt-private") && !content.includes("private-number-"));
  assert.ok(await receiver.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await capture(receiver, "partner-mobile");
  await log.getByLabel("接收端处理", { exact: true }).selectOption("superseded");
  await log.getByText("没有符合条件的事件").waitFor();
  await button(log, "清除筛选").click();
  await log.getByText("索引已更新", { exact: true }).waitFor();
  assert.equal(await log.locator("tbody tr").count(), 4);
  await button(log, "仅索引同步 1").click();
  await log.getByText("索引已更新", { exact: true }).waitFor();
  await log.getByText("共 1 条", { exact: false }).waitFor();
  const download = receiver.waitForEvent("download");
  await button(log, "下载凭据").click();
  const proof = JSON.parse(await require("node:fs/promises").readFile(await (await download).path(), "utf8"));
  assert.equal(JSON.parse(proof.acceptance.statement).outcome, "accepted");
  assert.equal(JSON.parse(proof.application.statement).effect, "metadata_index");
  assert.ok(await receiver.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await capture(receiver, "signed-mobile");
  await success(receiver, "/disable", async () => {
    await button(log, "停用接收方").click();
    await button(receiver.getByRole("dialog").last(), "确认").click();
  });
  await receiver.close();
  assert.deepEqual(errors, []);
});

test("预收核销 · 手机申请、独立过账、部分更正与月结一致", { timeout: 210000 }, async t => {
  const { fixture, login, go, button, capture, success, confirm, errors } = await workspace(t, "advance");
  const receipt = "#/r/fin.receipt/" + fixture.receipt;
  const region = p => p.getByRole("region", { name: "预收核销明细" });
  const mobile = await login("credit", receipt, true);
  const panel = region(mobile);
  const totals = async (expected) => {
    await panel.locator("dd").first().filter({ hasText: expected[0] }).waitFor();
    assert.deepEqual(await panel.locator("dd").allTextContents(), expected);
  };
  await totals(["25.00", "0.00", "0.00", "0.00"]);
  await button(panel, "申请核销").click();
  const form = mobile.getByRole("dialog", { name: "申请预收核销" });
  await form.getByLabel("应收单号").fill("no-invoice");
  await button(form, "查询").click();
  await form.getByText("当前客户没有匹配的未结清应收单。").waitFor();
  await form.getByLabel("应收单号").fill(fixture.invoiceCode);
  await button(form, "查询").click();
  await form.getByLabel("选择应收单").selectOption(fixture.invoice);
  await button(form, "填入上限").click();
  const amount = form.getByLabel("核销金额（元）");
  assert.equal(await amount.inputValue(), "18.00");
  await amount.fill("18.01");
  await form.getByLabel("核销依据").fill("依据双方对账回单抵扣预收款");
  await button(form, "生成待审凭证").click();
  await form.getByText(/金额须大于零/).waitFor();
  assert.equal(await form.getByLabel("核销依据").getAttribute("aria-invalid"), "false");
  await amount.fill("12");
  await form.getByText(/金额须大于零/).waitFor({state: "hidden"});
  await form.getByText(/过账后可核销 13.00/).waitFor();
  assert.ok(await form.evaluate(e => e.scrollWidth <= e.clientWidth + 1));
  await capture(mobile, "advance-request-mobile");
  await success(mobile, "/allocations", () => button(form, "生成待审凭证").click());
  await totals(["13.00", "12.00", "0.00", "0.00"]);
  await panel.getByText("待过账", { exact: true }).waitFor();
  assert.equal(await panel.getByRole("link", { name: /查看凭证/ }).count(), 0);
  assert.ok(await mobile.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  const finance = await login("director", receipt);
  const processVoucher = async () => {
    const route = await region(finance).getByRole("link", { name: /查看凭证 · 待提交/ }).getAttribute("href");
    const writer = await login("writer", route);
    await success(writer, "/actions/submit", () => button(writer, "提交审核").click());
    await writer.close();
    const auditor = await login("auditor", "#/inbox");
    await success(auditor, "/decision", () => confirm(auditor, "批准"));
    await auditor.close();
    const poster = await login("poster", route);
    await success(poster, "/actions/post", () => confirm(poster, "过账"));
    await poster.close();
    await finance.reload();
    await mobile.reload();
  };
  await processVoucher();
  await totals(["13.00", "0.00", "12.00", "0.00"]);
  await button(panel, "申请更正").click();
  const fix = mobile.getByRole("dialog", { name: "更正已过账核销" });
  await fix.getByLabel("更正金额（元）").fill("4.50");
  await fix.getByLabel("更正依据").fill("客户确认部分改为保留预付款");
  await success(mobile, "/reverse", () => button(fix, "生成待审凭证").click());
  await panel.getByText(/可更正 7.50/).waitFor();
  await totals(["13.00", "0.00", "12.00", "4.50"]);
  await finance.reload();
  await processVoucher();
  await totals(["17.50", "0.00", "7.50", "0.00"]);
  await capture(mobile, "advance-settled-mobile");
  await region(finance).getByText(/后续净核销/).waitFor();
  await region(finance).scrollIntoViewIfNeeded();
  await capture(finance, "advance-settled");
  await go(finance, "#/r/fin.period/" + fixture.period);
  const checks = await success(finance, "/actions/start_close", () => button(finance, "开始关账检查").click());
  assert.equal(checks.close_checks.blocking, false);
  const close = finance.getByRole("region", { name: "月结核对" });
  await close.getByText("预收后续核销").waitFor();
  await close.getByText("预收核销更正").waitFor();
  assert.equal(checks.close_checks.sales.advance_corrected, "4.50");
  assert.equal((await success(finance, "/actions/close", () => confirm(finance, "关闭期间"))).state, "closed");
  await finance.close();
  await mobile.close();
  assert.deepEqual(errors, []);
});


test("退货结算 · 分岗抵减、撤回、支出核对和月结", { timeout: 180000 }, async t => {
  const { fixture, login, go, button, capture, success, confirm, errors } = await workspace(t, "credit");
  const post = async id => {
    const route = "#/r/fin.voucher/" + id;
    const author = await login("writer", route);
    await success(author, "/actions/submit", () => button(author, "提交审核").click());
    await author.close();
    const approver = await login("auditor", "#/inbox");
    await success(approver, "/decision", () => confirm(approver, "批准"));
    await approver.close();
    const poster = await login("poster", route);
    const saved = await success(poster, "/actions/post", () => confirm(poster, "过账"));
    assert.equal(saved.state, "posted");
    await poster.close();
  };
  const finance = await login("director", "#/r/erp.sales_return/" + fixture.returned);
  await button(finance, "财务核对退货").click();
  const preview = finance.getByRole("dialog", { name: "财务核对退货" });
  await preview.getByLabel("财务复核依据").fill("按签收单核对原发票和入库凭据");
  assert.deepEqual((await preview.locator("dd").allTextContents()).slice(0, 3), ["9.00", "6.00", "3.00"]);
  await capture(finance, "return-preview");
  const note = await success(finance, "/actions/close", () => button(preview, "确认抵减并关闭退货单").click());
  const history = finance.getByRole("region", { name: "退货结算记录" });
  await history.getByRole("link", { name: /查看凭证/ }).waitFor();
  assert.equal(note.state, "closed");
  await post(note.links.find(x => x.entity === "fin.voucher").id);
  await go(finance, "#/r/fin.ar_invoice/" + fixture.invoice);
  const facts = finance.getByRole("region", { name: "应收抵减" });
  await facts.waitFor();
  assert.deepEqual(await facts.locator("dd").allTextContents(), ["18.00", "9.00", "9.00"]);
  const receipt = "#/r/fin.receipt/" + fixture.receipt;
  const ar = await login("credit", receipt, true);
  const panel = ar.getByRole("region", { name: "客户退款明细" });
  const form = async (amount, ref) => {
    await button(ar, "登记客户退款").click();
    const dlg = ar.getByRole("dialog", { name: "登记客户退款" });
    await dlg.getByLabel("退款金额（元）").fill(amount);
    await dlg.getByLabel("银行支出流水号").fill(ref);
    await dlg.getByLabel("退款依据").fill("客户退款回单核对");
    return dlg;
  };
  const first = await form("3.01", "OUT-UI-3");
  await button(first, "确认登记").click();
  await first.getByText(/最多两位小数/).waitFor();
  await first.getByLabel("退款金额（元）").fill("2.99");
  await success(ar, "/actions/refund", () => button(first, "确认登记").click());
  await button(panel, "撤回登记").click();
  const cancel = ar.getByRole("dialog", { name: "撤回退款登记" });
  await cancel.getByLabel("撤回原因").fill("按原始回单更正金额");
  await success(ar, "/withdraw", () => button(cancel, "确认撤回").click());
  await panel.getByText("已撤回", { exact: true }).waitFor();
  const final = await form("3.00", "OUT-UI-3");
  assert.ok(await button(final, "确认登记").evaluate(node => {
    const rect = node.getBoundingClientRect();
    return node.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2));
  }), "The previous success notice must not intercept confirmation");
  await capture(ar, "refund-register-mobile");
  await success(ar, "/actions/refund", () => button(final, "确认登记").click());
  await panel.locator("article").getByText("待核对支出", { exact: true }).waitFor();
  await capture(ar, "refund-pending-mobile");
  assert.ok(await ar.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await go(finance, "#/r/fin.bank_statement/" + fixture.bank);
  const bank = await success(finance, "/actions/match", () => confirm(finance, "复核支出"));
  assert.equal(bank.state, "matched");
  await button(panel, "刷新退款状态").click();
  await panel.getByText("已匹配支出", { exact: true }).waitFor();
  assert.deepEqual((await panel.locator("dd").allTextContents()).slice(0, 3), ["0.00", "0.00", "3.00"]);
  assert.equal(await button(panel, "撤回登记").count(), 0);
  await capture(ar, "refund-record-mobile");
  await ar.reload();
  await panel.getByText("已匹配支出", { exact: true }).waitFor();
  await ar.close();
  await go(finance, receipt);
  const voucher = await finance.getByRole("region", { name: "客户退款明细" })
    .getByRole("link", { name: /查看凭证/ }).getAttribute("href");
  await post(voucher.split("/").at(-1));
  await go(finance, "#/r/fin.period/" + fixture.period);
  const closing = await success(finance, "/actions/start_close", () => button(finance, "开始关账检查").click());
  assert.equal(closing.close_checks.blocking, false);
  const check = finance.getByRole("region", { name: "月结核对" });
  await check.getByText("已确认客户退款").waitFor();
  await check.getByText("冲减应收").waitFor();
  await check.scrollIntoViewIfNeeded();
  await capture(finance, "refund-reconcile");
  const closed = await success(finance, "/actions/close", () => confirm(finance, "关闭期间"));
  assert.equal(closed.state, "closed");
  await finance.close();
  assert.deepEqual(errors, []);
});


test("销售成本结转 · 采购来源、报废、期间规则与凭证", { timeout: 120000 }, async t => {
  const { fixture, login, button, capture, success, errors } = await workspace(t, "costs");
  const page = await login("director", "#/m/fin/ledger");
  const open = button(page, "销售成本结转");
  await open.waitFor();
  assert.equal(await open.isEnabled(), false);
  await page.getByLabel("期间", { exact: true }).selectOption(fixture.period);
  await open.click();
  const sheet = page.getByRole("dialog", { name: fixture.period + " 销售成本结转" });
  const path = "/finance/sales-costs/" + fixture.period;
  await sheet.getByLabel("启用本期销售成本核对").check();
  await sheet.getByLabel("销售成本科目").selectOption(fixture.cost);
  await sheet.getByLabel("退货报废科目").selectOption(fixture.loss);
  const initial = await success(page, path, () => button(sheet, "保存本期规则").click());
  assert.equal(initial.version, 1);
  await sheet.getByText("可制证", { exact: true }).waitFor();
  await sheet.getByRole("link", { name: fixture.shipment }).waitFor();
  await sheet.getByText("7.50", { exact: true }).waitFor();
  await capture(page, "sales-costs");
  await button(sheet.getByRole("row").filter({ hasText: fixture.shipment }), "查看来源").click();
  const origin = page.getByRole("dialog", { name: "成本来源 · " + fixture.shipment });
  await origin.getByText("批次 MIX").waitFor();
  assert.equal(await origin.getByRole("link").count(), 3);
  await capture(page, "sales-cost-origins");
  await origin.getByRole("button", { name: "关闭", exact: true }).click();
  await button(sheet, "生成成本凭证").click();
  const prepared = await success(page, path + "/prepare",
    () => button(page.getByRole("dialog", { name: "生成成本凭证", exact: true }), "确认").click());
  assert.equal(prepared.state, "draft");
  await sheet.getByText("凭证草稿", { exact: true }).waitFor();
  const link = sheet.getByRole("link", { name: /查看凭证/ });
  assert.ok((await link.getAttribute("href")).endsWith(prepared.voucher_id));
  await button(sheet, "撤销结转").click();
  const undo = page.getByRole("dialog", { name: "撤销结转", exact: true });
  await undo.getByLabel("原因").fill("补充退货记录后重新结转");
  const reversed = await success(page, path + "/reverse", () => button(undo, "确认").click());
  assert.equal(reversed.state, "cancelled");
  await sheet.getByText("可制证", { exact: true }).waitFor();
  await page.close();
  assert.deepEqual(errors, []);
});


test("采购应付 · 分岗匹配、退回、重登与支出核验", { timeout: 145000 }, async t => {
  const { fixture, login, go, button, capture, success, confirm, errors } = await workspace(t, "purchase");
  const setup = await login("director", "#/m/fin/ledger");
  await button(setup, "采购记账规则").click();
  const rules = setup.getByRole("dialog", { name: "采购记账规则" });
  await rules.locator("#posting-payable").waitFor();
  await capture(setup, "purchase-rules");
  const revision = await success(setup, "/finance/purchase-posting", () => button(rules, "保存规则").click());
  assert.equal(revision.version, 2);
  await setup.close();
  const ap = await login("ap", "#/r/erp.purchase_order/" + fixture.po);
  const po = await success(ap, "/actions/invoice", () => button(ap, "登记采购发票").click());
  const invoice = po.links.find(x => x.entity === "fin.ap_invoice").id;
  await ap.waitForURL(url => url.hash === "#/r/fin.ap_invoice/" + invoice);
  await button(ap, "编辑").click();
  const form = ap.getByRole("dialog").last();
  await form.locator("#f-invoice_no").fill("AP-UI-0102");
  await success(ap, "/fin/ap-invoices/" + invoice, () => button(form, "保存修改").click());
  await form.waitFor({ state: "detached" });
  const check = await success(ap, "/actions/check", () => button(ap, "执行三单匹配").click());
  assert.equal(check.match_status, "matched");
  await ap.getByText("合格数量充足", { exact: true }).waitFor();
  assert.equal(await button(ap, "提交差异审批").count(), 0);
  await capture(ap, "purchase-check");
  const confirmed = await success(ap, "/actions/match", () => confirm(ap, "确认应付（匹配通过）"));
  assert.equal(confirmed.state, "approved");
  await go(ap, "#/m/fin/ap-invoice");
  await button(ap, "应付账龄").click();
  const aging = ap.getByRole("dialog", { name: "应付账龄" });
  await aging.getByText("可申请 33.90", { exact: true }).waitFor();
  await capture(ap, "purchase-aging");
  await aging.getByRole("link", { name: confirmed.code }).click();
  const derived = await success(ap, "/actions/pay", () => button(ap, "生成付款申请").click());
  const payment = derived.links.find(x => x.entity === "fin.payment").id;
  const payRoute = "#/r/fin.payment/" + payment;
  await ap.waitForURL(url => url.hash === payRoute);
  await success(ap, "/actions/submit", () => button(ap, "提交审批").click());
  await ap.close();
  const approver = await login("director", "#/inbox");
  await success(approver, "/decision", () => confirm(approver, "批准"));
  await approver.close();
  const cashier = await login("cashier", payRoute);
  const first = await success(cashier, "/actions/execute", () => confirm(cashier, "登记银行交易号", "TX-SEPARATE-1"));
  assert.equal(first.state, "executing");
  await cashier.getByRole("region", { name: "线下付款核验" }).getByText(/等待另一位/).waitFor();
  assert.equal(await button(cashier, "登记银行退回").count(), 0);
  await capture(cashier, "purchase-pending");
  const reviewer = await login("reviewer", payRoute, true);
  const failure = await success(reviewer, "/rejection", () => confirm(reviewer, "登记银行退回", "退回回单 P-1 对方户名核验未通过"));
  assert.equal(failure.state, "failed");
  await cashier.reload();
  const second = await success(cashier, "/actions/execute", () => confirm(cashier, "登记银行交易号", "TX-SEPARATE-2"));
  assert.equal(second.state, "executing");
  await cashier.close();
  await go(reviewer, "#/r/fin.bank_statement/" + fixture.bank);
  const linked = await success(reviewer, "/actions/match", () => confirm(reviewer, "复核支出"));
  assert.equal(linked.state, "matched");
  await go(reviewer, payRoute);
  await reviewer.getByText(/支出流水已核对/).waitFor();
  await capture(reviewer, "purchase-settled-mobile");
  assert.ok(await reviewer.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await go(reviewer, "#/r/fin.ap_invoice/" + invoice);
  await reviewer.locator(".detail-head .title").getByText("已付清", { exact: true }).first().waitFor();
  const history = reviewer.getByRole("list", { name: "最近状态变更" });
  await history.waitFor();
  assert.deepEqual(await history.getByRole("listitem").allTextContents(), ["草稿", "已确认应付", "已付清"]);
  await capture(reviewer, "purchase-invoice-mobile");
  await reviewer.close();
  assert.deepEqual(errors, []);
});


