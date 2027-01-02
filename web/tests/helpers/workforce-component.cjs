// Actual WorkforceWorkbench, API, model and commands; deterministic hooks/network.
// Not a browser and not a business backend integration test.
const fs = require("node:fs"),
  path = require("node:path"),
  vm = require("node:vm"),
  assert = require("node:assert/strict");
const { createRequire } = require("node:module"),
  { webcrypto } = require("node:crypto");
const { values } = require("node:util").parseArgs({
  options: {
    source: { type: "string" },
    output: { type: "string" },
    typescript: { type: "string" },
  },
});
const root = path.resolve(values.source),
  output = path.resolve(values.output),
  ts = require(
    values.typescript ||
      createRequire(path.join(root, "web/package.json")).resolve("typescript"),
  );
const cache = new Map(),
  slots = new Map(),
  listeners = new Map(),
  storage = new Map(),
  calls = [];
let current,
  position,
  dirty = false,
  effects = [],
  visited,
  tree,
  epoch = 0,
  deny = false,
  heldRead = null,
  loseWrite = false,
  denyInboxOnce = false,
  changeEpochOnWrite = false,
  employeeCounter = 0,
  failBeforeCommit = false,
  loseAbandonReply = false,
  confirmValue = true;
const same = (a, b) =>
  a && b && a.length === b.length && a.every((v, i) => Object.is(v, b[i]));
const marker = (name) =>
  Object.assign(() => null, { displayName: name, marker: true });
const react = {
  Fragment: Symbol("Fragment"),
  createElement(type, props, ...children) {
    return {
      type,
      props: { ...props, ...(children.length ? { children } : {}) },
    };
  },
  useState(initial) {
    const state = current,
      at = position++;
    if (!state[at])
      state[at] = {
        value: typeof initial === "function" ? initial() : initial,
      };
    return [
      state[at].value,
      (value) => {
        const next =
          typeof value === "function" ? value(state[at].value) : value;
        if (!Object.is(next, state[at].value)) {
          state[at].value = next;
          dirty = true;
        }
      },
    ];
  },
  useRef(initial) {
    const at = position++;
    if (!current[at]) current[at] = { current: initial };
    return current[at];
  },
  useEffect(fn, deps) {
    const state = current,
      at = position++;
    if (!state[at] || !same(state[at].deps, deps)) {
      const prev = state[at];
      state[at] = { deps };
      effects.push(() => {
        prev?.cleanup?.();
        state[at].cleanup = fn();
      });
    }
  },
};
class RequestError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}
const response = (value, status = 200) =>
  new Response(JSON.stringify(value), { status });
const actor = { tenant_id: "tenant", user_id: "alice" };
const summary = {
  id: "summary-a",
  summary_id: "summary-a",
  version: 1,
  values: {
    employee_id: "person-a",
    start_at: "2026-11-12T01:00:00Z",
    end_at: "2026-11-12T02:00:00Z",
    timezone: "Asia/Shanghai",
    unit: "days",
    quantity: "0.5",
    rule_version: "rule",
    unit_id: "unit-a",
    verification_status: "local_manual_receipt_recorded",
  },
  approval_status: "waiting_approval",
  process_id: "process-a",
  process_version: 2,
  current_verification: "usable",
  approver_user_ids: ["alice"],
  actions: { approve: true, reject: true, transfer: false, revoke: false },
};
const commandResults = new Map();
async function fetcher(url, options = {}) {
  const route = String(url).replace("/api/enterprise/workforce", ""),
    h = new Headers(options.headers),
    method = options.method || "GET",
    body = options.body ? JSON.parse(options.body) : null;
  calls.push({
    route,
    method,
    body,
    signal: options.signal,
    headers: [
      h.get("X-Work-Tenant-Id"),
      h.get("X-Work-User-Id"),
      h.get("X-Work-Identity-Version"),
    ],
  });
  if (
    h.get("X-Work-User-Id") !== actor.user_id ||
    h.get("X-Work-Tenant-Id") !== actor.tenant_id ||
    (h.has("X-Work-Identity-Version") &&
      Number(h.get("X-Work-Identity-Version")) !== epoch)
  )
    return response(
      { detail: { code: "identity_changed", message: "身份代际已变化" } },
      409,
    );
  if (route === "/bootstrap")
    return response({
      protocol: "enterprise_workforce_privacy_v1",
      identity: { ...actor, identity_version: epoch },
      actions: { register_employee: true, propose_binding: true },
      definition_options: [],
      inbox_sections: ["employees", "summaries"],
    });
  if (route.startsWith("/inbox?")) {
    if (denyInboxOnce) {
      denyInboxOnce = false;
      return response(
        { detail: { code: "access_denied", message: "刷新时权限已撤销" } },
        403,
      );
    }
    const section = new URL("https://test.invalid" + route).searchParams.get(
      "section",
    );
    return response({
      section,
      identity_version: epoch,
      count_is_total: false,
      items:
        section === "summaries"
          ? [summary]
          : [
              {
                id: "person-a",
                employee_id: "person-a",
                employee_code: "EMP1",
                display_name: "当前员工",
                unit_id: "unit-a",
                version: 3,
                binding_id: "binding-a",
                binding_version: 2,
                actions: { create_evidence: true },
              },
            ],
      next_cursor: null,
      has_more: false,
    });
  }
  if (route === "/summaries/summary-a") {
    if (heldRead) {
      const held = heldRead;
      heldRead = null;
      return held.promise;
    }
    return deny
      ? response(
          { detail: { code: "access_denied", message: "完整字段权限已撤销" } },
          403,
        )
      : response(summary);
  }
  if (route === "/employees" && method === "POST") {
    if (failBeforeCommit) {
      failBeforeCommit = false;
      throw new TypeError("Original POST retained in flight, not delivered");
    }
    const receipt = {
      employee_id: "employee-created-" + ++employeeCounter,
      employee_code: body.employee_code,
      display_name: body.display_name,
      unit_id: body.unit_id,
      version: 1,
    };
    commandResults.set(body.idempotency_key, {
      found: true,
      action: "employee.create",
      receipt,
    });
    if (loseWrite) {
      loseWrite = false;
      throw new TypeError("Lost response after commit");
    }
    if (changeEpochOnWrite) epoch = 2;
    return response(receipt);
  }
  if (route.startsWith("/commands/") && route.endsWith("/abandon")) {
    assert.equal(method, "POST");
    assert.equal(body, null);
    const key = decodeURIComponent(route.split("/").at(-2));
    const old = commandResults.get(key),
      state =
        old && old.state !== "known_abandoned"
          ? "known_committed"
          : "known_abandoned";
    const value = { state, identity_version: epoch, idempotency_key: key };
    if (state === "known_abandoned")
      commandResults.set(key, { found: true, ...value });
    if (loseAbandonReply) {
      loseAbandonReply = false;
      throw new TypeError("Abandon response lost after fence committed");
    }
    return response(value);
  }
  if (route.startsWith("/commands/"))
    return response(
      commandResults.get(decodeURIComponent(route.split("/").at(-1))) || {
        found: false,
      },
    );
  throw new Error("Unexpected route " + method + " " + route);
}
const document = {
  visibilityState: "visible",
  addEventListener: (n, f) => listeners.set("document:" + n, f),
  removeEventListener: (n, f) => {
    if (listeners.get("document:" + n) === f) listeners.delete("document:" + n);
  },
};
const window = {
  confirm: () => confirmValue,
  addEventListener: (n, f) => listeners.set("window:" + n, f),
  removeEventListener: (n, f) => {
    if (listeners.get("window:" + n) === f) listeners.delete("window:" + n);
  },
};
const sessionStorage = {
  getItem: (k) => storage.get(k) || null,
  setItem: (k, v) => storage.set(k, v),
  removeItem: (k) => storage.delete(k),
};
function load(file) {
  const absolute = path.join(root, "web/src/enterprise", file);
  if (cache.has(absolute)) return cache.get(absolute).exports;
  const module = { exports: {} };
  cache.set(absolute, module);
  const code = ts.transpileModule(fs.readFileSync(absolute, "utf8"), {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.React,
    },
  }).outputText;
  const require = (name) => {
    if (name === "react") return react;
    if (name === "./api") return { RequestError };
    if (name === "./WorkforceForms")
      return { WorkforceForm: marker("WorkforceForm") };
    if (name === "./WorkforceAvailability")
      return { WorkforceAvailability: marker("WorkforceAvailability") };
    if (name.endsWith(".css")) return {};
    if (name.startsWith("./")) {
      const rel = name.slice(2);
      return load(
        fs.existsSync(path.join(root, "web/src/enterprise", rel + ".ts"))
          ? rel + ".ts"
          : rel + ".tsx",
      );
    }
    throw new Error("Unexpected require " + name);
  };
  vm.runInNewContext(
    code,
    {
      require,
      module,
      exports: module.exports,
      React: react,
      fetch: fetcher,
      Headers,
      Response,
      Blob,
      AbortController,
      URL,
      URLSearchParams,
      FormData,
      console,
      crypto: webcrypto,
      sessionStorage,
      window,
      document,
    },
    { filename: absolute },
  );
  return module.exports;
}
const { WorkforceWorkbench } = load("WorkforceWorkbench.tsx");
const props = {
  user: { ...actor, name: "Alice", email: "a@example.invalid", role: "admin" },
  organization: {
    members: [
      { id: "alice", name: "本人" },
      { id: "bob", name: "主管" },
    ],
    units: [{ id: "unit-a", name: "研发", active: true }],
    positions: [],
    assignments: [],
  },
  onOpenRecord: () => {},
  onAccessLost: () => {},
};
function visit(node, at) {
  if (Array.isArray(node)) return node.map((v, i) => visit(v, at + ":" + i));
  if (!node || typeof node !== "object") return node;
  if (typeof node.type === "function" && !node.type.marker) {
    const id = at + ":" + node.type.name + ":" + (node.props.key ?? "");
    visited.add(id);
    if (!slots.has(id)) slots.set(id, []);
    current = slots.get(id);
    position = 0;
    return visit(node.type(node.props), id);
  }
  return {
    ...node,
    props: {
      ...node.props,
      children: visit(node.props.children ?? [], at + ":children"),
    },
  };
}
function render() {
  dirty = false;
  effects = [];
  visited = new Set();
  tree = visit(react.createElement(WorkforceWorkbench, props), "root");
  for (const [id, state] of slots)
    if (!visited.has(id)) {
      for (const s of state) s?.cleanup?.();
      slots.delete(id);
    }
  for (const effect of effects) effect();
}
function nodes(node, out = []) {
  if (arguments.length === 0) node = tree;
  if (Array.isArray(node)) {
    node.forEach((v) => nodes(v, out));
    return out;
  }
  if (node && typeof node === "object") {
    out.push(node);
    nodes(node.props?.children ?? [], out);
  }
  return out;
}
const text = (node) =>
  Array.isArray(node)
    ? node.map(text).join("")
    : node && typeof node === "object"
      ? text(node.props?.children ?? [])
      : String(node ?? "");
const button = (label) => {
  const n = nodes().find((n) => n.type === "button" && text(n) === label);
  assert.ok(n, "Missing button " + label);
  return n;
};
async function settle() {
  for (let i = 0; i < 30; i++) {
    await new Promise(setImmediate);
    if (dirty) render();
  }
}
async function click(label) {
  button(label).props.onClick();
  if (dirty) render();
  await settle();
}
function form() {
  return nodes().find((n) => n.type?.displayName === "WorkforceForm");
}
const evidence = {
  paid_calls: 0,
  mechanism:
    "Actual WorkforceWorkbench API/model/command source; synthetic scheduler/hooks, not browser",
  checks: {},
};
(async () => {
  render();
  await settle();
  assert.ok(text(tree).includes("当前员工"));
  await click("登记独立人员");
  let f = form();
  assert.equal(f.props.spec.action, "employee.create");
  loseWrite = true;
  await f.props.onSend(f.props.spec, {
    version: 0,
    employee_code: "EMP2",
    display_name: "新员工",
    unit_id: "unit-a",
  });
  if (dirty) render();
  await settle();
  assert.ok(text(tree).includes("结果待核对"));
  assert.equal(calls.filter((c) => c.method === "POST").length, 1);
  const stored = [...storage.values()][0];
  assert.ok(stored.includes("employee.create"));
  assert.ok(!stored.includes("新员工"));
  assert.ok(!stored.includes("employee_code"));
  const original = calls.find((c) => c.method === "POST").body.idempotency_key;
  denyInboxOnce = true;
  await click("按原标识核对结果");
  assert.ok(calls.some((c) => c.route === "/commands/" + original));
  assert.equal(calls.filter((c) => c.method === "POST").length, 1);
  assert.equal(storage.size, 0);
  assert.ok(!text(tree).includes("employee-created-1"));
  assert.ok(!nodes().some((n) => n.props?.["aria-label"] === "本次办理回执"));
  evidence.checks.recovery_refresh_403_does_not_reveal_old_receipt = true;
  evidence.checks.original_key_get_only_recovery = true;
  evidence.checks.no_private_body_in_session_storage = true;
  await click("重新读取当前资料");
  await click("登记独立人员");
  f = form();
  denyInboxOnce = true;
  await f.props.onSend(f.props.spec, {
    version: 0,
    employee_code: "EMP3",
    display_name: "另一个员工",
    unit_id: "unit-a",
  });
  if (dirty) render();
  await settle();
  assert.ok(!text(tree).includes("employee-created-2"));
  assert.ok(!nodes().some((n) => n.props?.["aria-label"] === "本次办理回执"));
  evidence.checks.write_refresh_403_does_not_reveal_old_receipt = true;
  await click("重新读取当前资料");
  await click("可读审批摘要");
  await click("可读审批摘要"); // first navigation, then row same text is ambiguous: locate row explicitly below
  const row = nodes().find(
    (n) => n.type === "button" && n.props.className?.includes("wf-row"),
  );
  assert.ok(row);
  row.props.onClick();
  if (dirty) render();
  await settle();
  assert.ok(text(tree).includes("原件核验记录"));
  assert.ok(text(tree).includes("本人批准摘要"));
  deny = true;
  const row2 = nodes().find(
    (n) => n.type === "button" && n.props.className?.includes("wf-row"),
  );
  row2.props.onClick();
  if (dirty) render();
  await settle();
  assert.ok(!text(tree).includes("本人批准摘要"));
  assert.ok(!text(tree).includes("原件核验记录"));
  evidence.checks.current_field_403_hides_detail_and_actions = true;
  deny = false;
  await click("重新读取当前资料");
  const row3 = nodes().find(
    (n) => n.type === "button" && n.props.className?.includes("wf-row"),
  );
  let resolve;
  heldRead = { promise: new Promise((done) => (resolve = done)) };
  row3.props.onClick();
  if (dirty) render();
  await settle();
  const heldCall = calls.at(-1);
  await click("人员与账号");
  assert.equal(heldCall.signal.aborted, true);
  resolve(response(summary));
  await settle();
  assert.ok(!text(tree).includes("本人批准摘要"));
  assert.ok(text(tree).includes("当前员工"));
  evidence.checks.old_detail_aborted_and_late_body_hidden = true;

  // A retained original POST is not proof of non-commit. found:false may not
  // clear the key, and declining the explicit confirmation must send nothing.
  await click("登记独立人员");
  f = form();
  failBeforeCommit = true;
  await f.props.onSend(f.props.spec, {
    version: 0,
    employee_code: "LATE",
    display_name: "在途员工",
    unit_id: "unit-a",
  });
  if (dirty) render();
  await settle();
  const lateKey = calls
    .filter((c) => c.route === "/employees" && c.method === "POST")
    .at(-1).body.idempotency_key;
  await click("按原标识核对结果");
  assert.ok(storage.size === 1);
  assert.ok(text(tree).includes("仍不能排除请求正在途中"));
  assert.ok(!text(tree).includes("结束本次核对并重新读取"));
  const beforeCancel = calls.length;
  confirmValue = false;
  await click("确认原结果或取消未提交请求");
  assert.equal(calls.length, beforeCancel);
  assert.ok(storage.size === 1);
  evidence.checks.found_false_keeps_key_and_declined_confirm_sends_nothing = true;

  // The server writes its permanent fence but that reply is lost. The next GET
  // must recognize the tombstone, clear pending, and never resend original POST.
  confirmValue = true;
  loseAbandonReply = true;
  const postCount = calls.filter(
    (c) => c.route === "/employees" && c.method === "POST",
  ).length;
  await click("确认原结果或取消未提交请求");
  assert.equal(storage.size, 1);
  await click("按原标识核对结果");
  assert.equal(storage.size, 0);
  assert.equal(
    calls.filter((c) => c.route === "/employees" && c.method === "POST").length,
    postCount,
  );
  assert.ok(text(tree).includes("迟到的原请求不能再提交"));
  assert.equal(commandResults.get(lateKey).state, "known_abandoned");
  evidence.checks.lost_cancel_reply_recovers_tombstone_without_replay = true;

  // If business committed before explicit resolution, the meta-state does not
  // roll it back or expose an old private business receipt.
  await click("登记独立人员");
  f = form();
  loseWrite = true;
  await f.props.onSend(f.props.spec, {
    version: 0,
    employee_code: "COMMITTED",
    display_name: "已经提交员工",
    unit_id: "unit-a",
  });
  if (dirty) render();
  await settle();
  const committedKey = calls
    .filter((c) => c.route === "/employees" && c.method === "POST")
    .at(-1).body.idempotency_key;
  const committedResult = commandResults.get(committedKey).receipt;
  await click("确认原结果或取消未提交请求");
  assert.equal(storage.size, 0);
  assert.ok(text(tree).includes("没有撤销业务"));
  assert.equal(commandResults.get(committedKey).receipt, committedResult);
  assert.ok(!nodes().some((n) => n.props?.["aria-label"] === "本次办理回执"));
  evidence.checks.known_committed_reloads_current_without_rollback_or_old_receipt = true;
  await click("登记独立人员");
  f = form();
  changeEpochOnWrite = true;
  await f.props.onSend(f.props.spec, {
    version: 0,
    employee_code: "EMP4",
    display_name: "身份变更前员工",
    unit_id: "unit-a",
  });
  if (dirty) render();
  await settle();
  assert.ok(text(tree).includes("重新核验身份"));
  assert.ok(!text(tree).includes("当前员工"));
  assert.ok(!text(tree).includes("登记独立人员"));
  assert.ok(!nodes().some((n) => n.props?.["aria-label"] === "本次办理回执"));
  evidence.checks.identity_409_hides_all_old_body_and_no_auto_replay = true;
  assert.ok(
    calls
      .filter((c) => c.route !== "/bootstrap")
      .every(
        (c) =>
          c.headers[0] === "tenant" &&
          c.headers[1] === "alice" &&
          c.headers[2] === "0",
      ),
  );
  evidence.calls = calls.map(({ route, method, headers }) => ({
    route,
    method,
    headers,
  }));
  fs.writeFileSync(output, JSON.stringify(evidence, null, 2));
  process.stdout.write(JSON.stringify(evidence.checks) + "\n");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
