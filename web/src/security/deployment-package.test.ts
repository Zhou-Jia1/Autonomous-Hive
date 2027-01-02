import { describe, expect, it, vi } from "vitest";
import { detectWindowsPackageArchitecture } from "./deployment-package";

const coff = 128;
const optional = coff + 24;
const sections = optional + 240;
const headersSize = 512;
const rawSize = 512;

// Header-only test data, never executed or installed.
function fixture(machine = 0x8664) {
  const bytes = new ArrayBuffer(headersSize + rawSize);
  const view = new DataView(bytes);
  view.setUint16(0, 0x5a4d, true);
  view.setUint32(60, coff, true);
  view.setUint32(coff, 0x4550, true);
  view.setUint16(coff + 4, machine, true);
  view.setUint16(coff + 6, 1, true);
  view.setUint16(coff + 20, 240, true);
  view.setUint16(coff + 22, 0x22, true);
  view.setUint16(optional, 0x20b, true);
  view.setUint32(optional + 16, 0x1000, true);
  view.setUint32(optional + 32, 0x1000, true);
  view.setUint32(optional + 36, 0x200, true);
  view.setUint32(optional + 56, 0x2000, true);
  view.setUint32(optional + 60, headersSize, true);
  view.setUint16(optional + 68, 2, true);
  view.setUint32(optional + 108, 16, true);
  view.setUint32(sections + 8, rawSize, true);
  view.setUint32(sections + 12, 0x1000, true);
  view.setUint32(sections + 16, rawSize, true);
  view.setUint32(sections + 20, headersSize, true);
  view.setUint32(sections + 36, 0x60000020, true);
  return { bytes, view };
}

describe("本地 Windows 可执行文件架构", () => {
  it.each([[0x8664, "x64"], [0xaa64, "arm64"]] as const)("只从机器字段识别 %i", async (machine, architecture) => {
    const file = new Blob([fixture(machine).bytes], { type: "application/zip" });
    const reads = vi.spyOn(file, "slice");
    const result = await detectWindowsPackageArchitecture(file);
    expect(result.architecture).toBe(architecture);
    expect(result.message).toContain("启动程序架构");
    expect(reads.mock.calls.every(([, end]) => end !== undefined && end <= headersSize)).toBe(true);
    expect(reads.mock.calls.reduce((sum, [start, end]) => sum + (end! - start!), 0)).toBeLessThan(300);
  });

  type Edit = (view: DataView) => void;
  const cases: [string, Edit][] = [
    ["任意容器头", view => view.setUint16(0, 0x4b50, true)],
    ["PE 标记错误", view => view.setUint32(coff, 0x1234, true)],
    ["指向 DOS 头内部", view => view.setUint32(60, 16, true)],
    ["负偏移", view => view.setUint32(60, 0xffffffff, true)],
    ["超出文件的 PE 偏移", view => view.setUint32(60, 0x7fffffff, true)],
    ["未标记为可执行文件", view => view.setUint16(coff + 22, 0, true)],
    ["动态链接库", view => view.setUint16(coff + 22, 0x2002, true)],
    ["系统映像", view => view.setUint16(coff + 22, 0x1002, true)],
    ["不支持的 32 位机器", view => view.setUint16(coff + 4, 0x14c, true)],
    ["节数为零", view => view.setUint16(coff + 6, 0, true)],
    ["节数超过加载器上限", view => view.setUint16(coff + 6, 97, true)],
    ["PE32 与 64 位机器冲突", view => view.setUint16(optional, 0x10b, true)],
    ["目录超出可选头", view => view.setUint32(optional + 108, 17, true)],
    ["头部不足以容纳节表", view => view.setUint32(optional + 60, 128, true)],
    ["文件截断在声明的证书范围内", view => {
      view.setUint32(optional + 112 + 32, headersSize + rawSize, true);
      view.setUint32(optional + 112 + 36, 16, true);
    }],
    ["原始节超出文件", view => view.setUint32(sections + 16, rawSize + 1, true)],
    ["节覆盖文件头", view => view.setUint32(sections + 20, headersSize - 1, true)],
    ["节超出映像", view => view.setUint32(sections + 12, 0xf0000000, true)],
    ["入口地址不在有效节", view => view.setUint32(optional + 16, 0, true)],
    ["入口没有执行属性", view => view.setUint32(sections + 36, 0x40000040, true)],
  ];
  it.each(cases)("%s 时没有候选架构", async (_, edit) => {
    const { bytes, view } = fixture();
    edit(view);
    expect((await detectWindowsPackageArchitecture(new Blob([bytes]))).architecture).toBeNull();
  });

  it.each([0, 63, coff + 1, optional + 111, sections + 39, headersSize + rawSize - 1])(
    "文件在 %i 字节处截断时无法确定架构", async size => {
      const file = new Blob([fixture().bytes.slice(0, size)]);
      expect((await detectWindowsPackageArchitecture(file)).architecture).toBeNull();
    },
  );

  it("本地文件被移动或读取失败时返回可展示的中文结果", async () => {
    const file = new Blob([fixture().bytes]);
    vi.spyOn(file, "slice").mockImplementation(() => { throw new Error("gone"); });
    expect(await detectWindowsPackageArchitecture(file)).toMatchObject({ architecture: null, message: expect.stringContaining("读取失败") });
  });
});
