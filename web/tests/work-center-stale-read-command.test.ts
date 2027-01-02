import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdtempSync, mkdirSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { basename, dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, it } from "vitest";

it("实际 read 命令旧 A 403 保留 B 读取，迟来 A 数据重核权限，原键不丢且当前 B 403 全清", () => {
  const tests = dirname(fileURLToPath(import.meta.url));
  const source = resolve(tests, "../..");
  const require = createRequire(import.meta.url);
  const temporaryRoot = realpathSync(tmpdir());
  const directory = mkdtempSync(join(temporaryRoot, "hive-workcenter-command-"));
  const output = join(directory, "actual-read-command.json");
  try {
    const child = spawnSync(process.execPath, [join(tests, "helpers/workcenter-stale-read-command.cjs"),
      "--source", source, "--output", output, "--typescript", require.resolve("typescript")], {
      cwd: source, encoding: "utf8", timeout: 20_000, maxBuffer: 2 * 1024 * 1024,
    });
    expect(child.error, child.stderr).toBeUndefined();
    expect(existsSync(output), child.stderr || child.stdout).toBe(true);
    const bytes = readFileSync(output);
    const evidence = JSON.parse(bytes.toString("utf8"));
    const destination = process.env.HIVE_WORKCENTER_COMPONENT_EVIDENCE_DIR;
    if (destination) {
      mkdirSync(destination, { recursive: true });
      const name = `read-command-${process.pid}-${Date.now()}`;
      writeFileSync(join(destination, `${name}.json`), bytes, { flag: "wx" });
      writeFileSync(join(destination, `${name}.log`), `${child.stdout}\n${child.stderr}`, { flag: "wx" });
    }
    expect(child.status, child.stderr).toBe(0);
    expect(evidence.source_sha256).toBe(createHash("sha256").update(
      readFileSync(join(source, "web/src/enterprise/WorkCenter.tsx"))).digest("hex"));
    expect(evidence.afterOldRead403).toMatchObject({ detail: "b", listAborted: false, loading: true, unknownA: 1 });
    expect(evidence.afterNewList.rows).toEqual([{ id: "b", title: "Fresh B from newer list" }]);
    expect(evidence.readsAfterDenied).toBeGreaterThanOrEqual(1);
    expect(evidence.afterNewerDenial.rows.some((item: { id: string }) => item.id === "a")).toBe(false);
    expect(evidence.afterRestoration.rows.find((item: { id: string }) => item.id === "a")?.title)
      .toBe("Restored A from current full read");
    expect(evidence.originalRetained).toBe(true);
    expect(evidence.afterCurrentRead403).toEqual({ detailPresent: false, notifications: 0, unknownA: 1, unknownB: 1 });
    expect(evidence.provider_calls).toBe(0);
    expect(evidence.real_network_calls).toBe(0);
  } finally {
    const target = realpathSync(directory);
    if (dirname(target) !== temporaryRoot || !basename(target).startsWith("hive-workcenter-command-")) {
      throw new Error("Refusing cleanup outside this test's temporary directory.");
    }
    rmSync(target, { recursive: true, force: true });
  }
}, 25_000);
