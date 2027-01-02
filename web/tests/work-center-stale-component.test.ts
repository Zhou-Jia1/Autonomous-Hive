import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdtempSync, mkdirSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { basename, dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, it } from "vitest";

it("实际 WorkCenter 闭包：旧 A 403 不影响新列表与 B 200，当前 B 403 仍清空读取面", () => {
  const tests = dirname(fileURLToPath(import.meta.url));
  const source = resolve(tests, "../..");
  const helper = join(tests, "helpers/workcenter-stale-callback.cjs");
  const require = createRequire(import.meta.url);
  const temporaryRoot = realpathSync(tmpdir());
  const directory = mkdtempSync(join(temporaryRoot, "hive-workcenter-component-"));
  const output = join(directory, "actual-component-evidence.json");
  try {
    const child = spawnSync(process.execPath, [helper, "--source", source, "--output", output,
      "--typescript", require.resolve("typescript")], {
      cwd: source, encoding: "utf8", timeout: 20_000, maxBuffer: 2 * 1024 * 1024,
    });
    expect(child.error, child.stderr).toBeUndefined();
    expect(existsSync(output), child.stderr || child.stdout).toBe(true);
    const evidenceBytes = readFileSync(output);
    const evidence = JSON.parse(evidenceBytes.toString("utf8"));
    // Keep the child's observed transitions, not an AST/string mirror of the fix.
    const evidenceDirectory = process.env.HIVE_WORKCENTER_COMPONENT_EVIDENCE_DIR;
    if (evidenceDirectory) {
      mkdirSync(evidenceDirectory, { recursive: true });
      const name = `component-${process.pid}-${Date.now()}`;
      writeFileSync(join(evidenceDirectory, `${name}.json`), evidenceBytes, { flag: "wx" });
      writeFileSync(join(evidenceDirectory, `${name}.log`), `${child.stdout}\n${child.stderr}`, { flag: "wx" });
    }
    expect(child.status, child.stderr).toBe(0);
    expect(evidence.paid_calls).toBe(0);
    expect(evidence.requested.every((entry: { method: string }) => entry.method === "GET")).toBe(true);
    expect(evidence.source_sha256).toBe(createHash("sha256").update(
      readFileSync(join(source, "web/src/enterprise/WorkCenter.tsx"))).digest("hex"));
    expect(evidence.modules.map((path: string) => path.split(/[\\/]/).at(-1))).toEqual([
      "WorkCenter.tsx", "work-center-model.ts", "work-center-commands.ts",
    ]);
    expect(evidence.afterOldCallback).toEqual({ detail: "b", rows: ["a", "b"], newListAborted: false });
    expect(evidence.afterFreshResponse.newListAborted).toBe(false);
    expect(evidence.afterFreshResponse.rows.find((row: { id: string }) => row.id === "b")?.title)
      .toBe("Fresh current B");
    expect(evidence.afterCurrentCallback).toEqual({ detailPresent: false, rows: [] });
  } finally {
    const target = realpathSync(directory);
    if (dirname(target) !== temporaryRoot || !basename(target).startsWith("hive-workcenter-component-")) {
      throw new Error("Refusing cleanup outside the test's exact temporary directory.");
    }
    rmSync(target, { recursive: true, force: true });
  }
}, 25_000);
