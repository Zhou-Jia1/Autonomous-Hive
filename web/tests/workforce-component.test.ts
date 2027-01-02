import { spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import {
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  writeFileSync,
  mkdirSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve, dirname, basename } from "node:path";
import { fileURLToPath } from "node:url";
import { it, expect } from "vitest";
it("正式人员工作台容器：丢回执原键GET恢复、字段403隐藏、旧响应取消及epoch409不重放", () => {
  const tests = dirname(fileURLToPath(import.meta.url)),
    root = resolve(tests, "../.."),
    temporary = realpathSync(tmpdir()),
    directory = mkdtempSync(join(temporary, "hive-workforce-component-")),
    output = join(directory, "evidence.json");
  try {
    const child = spawnSync(
      process.execPath,
      [
        join(tests, "helpers/workforce-component.cjs"),
        "--source",
        root,
        "--output",
        output,
        "--typescript",
        createRequire(import.meta.url).resolve("typescript"),
      ],
      {
        cwd: root,
        encoding: "utf8",
        timeout: 25_000,
        maxBuffer: 2 * 1024 * 1024,
      },
    );
    if (process.env.HIVE_WORKFORCE_UI_EVIDENCE_DIR) {
      mkdirSync(process.env.HIVE_WORKFORCE_UI_EVIDENCE_DIR, {
        recursive: true,
      });
      writeFileSync(
        join(process.env.HIVE_WORKFORCE_UI_EVIDENCE_DIR, "component.log"),
        child.stdout + child.stderr,
      );
    }
    expect(child.error, child.stderr).toBeUndefined();
    expect(child.status, child.stdout + child.stderr).toBe(0);
    const bytes = readFileSync(output),
      evidence = JSON.parse(bytes.toString());
    expect(evidence.paid_calls).toBe(0);
    expect(Object.keys(evidence.checks)).toHaveLength(10);
    expect(Object.values(evidence.checks).every((v) => v === true)).toBe(true);
    if (process.env.HIVE_WORKFORCE_UI_EVIDENCE_DIR)
      writeFileSync(
        join(process.env.HIVE_WORKFORCE_UI_EVIDENCE_DIR, "component.json"),
        bytes,
      );
  } finally {
    const target = realpathSync(directory);
    if (
      dirname(target) !== temporary ||
      !basename(target).startsWith("hive-workforce-component-")
    )
      throw new Error("Unsafe test cleanup target");
    rmSync(target, { recursive: true, force: true });
  }
}, 30_000);
