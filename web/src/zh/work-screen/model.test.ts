import { describe, expect, it } from "vitest";
import { engines, eventLabel, label, number, stages, stamp } from "./model";

describe("工作大屏展示契约", () => {
  it("工作范围覆盖原生蜂巢、助理、编码与安全", () => expect(engines.map(row => row.id)).toEqual(["all", "hive", "assistant", "coding", "security"]));
  it("受阻与协作、停止与完成分别展示", () => { expect(new Set(stages.map(row => row.id)).size).toBe(6); expect(label("blocked")).not.toBe(label("completed")); expect(label("unknown")).toBe("结果待核对"); });
  it("只描述真实事件类型，不猜测业务结果", () => { expect(eventLabel("tool.completed")).toBe("工具调用完成"); expect(eventLabel("worker.fault")).toBe("工蜂遇到问题"); expect(eventLabel("future.unknown")).toBe("任务事件"); });
  it("时间按上海时区显示，数字无虚构增长", () => { expect(stamp("2026-11-30T00:01:02Z")).toBe("08:01:02"); expect(number(0)).toBe("0"); expect(number(2000000)).toBe("2,000,000"); });
});
