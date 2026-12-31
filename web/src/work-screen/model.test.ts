import { describe, expect, it } from "vitest";
import { engines, eventLabel, label, number, stages, stamp } from "./model";

describe("Work screen contract", () => {
  it("Limits the scope to native Hive tasks and coding", () => expect(engines.map(row => row.id)).toEqual(["all", "hive", "coding"]));
  it("Separates blocked from active and stopped from completed", () => { expect(new Set(stages.map(row => row.id)).size).toBe(6); expect(label("blocked")).not.toBe(label("completed")); expect(label("unknown")).toBe("Check result"); });
  it("Shows only recorded events without inferring outcomes", () => { expect(eventLabel("tool.completed")).toBe("Tool call completed"); expect(eventLabel("worker.fault")).toBe("Worker encountered an issue"); expect(eventLabel("future.unknown")).toBe("Task event"); });
  it("Uses Shanghai time and recorded totals", () => { expect(stamp("2026-11-30T00:01:02Z")).toBe("08:01:02"); expect(number(0)).toBe("0"); expect(number(2000000)).toBe("2,000,000"); });
});
